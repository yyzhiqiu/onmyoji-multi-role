import asyncio
import inspect
import json
import re
from datetime import datetime
from pydantic import BaseModel, StrictStr
from pathlib import Path
from fastapi import APIRouter,Body,Depends,HTTPException,WebSocket,WebSocketDisconnect
from fastapi.responses import FileResponse,PlainTextResponse
from module import role_profiles as profiles,role_store
from module.config.config import Config
from module.config.utils import convert_to_underscore
from module.server import script_router as native
from module.server.role_logs import readable, local_stamp
from module.server.home_router import home_menu,home_test,chinese_translate,additional_translate

router=APIRouter()
@router.get('/role-catalog')
def catalog():
    from module import role_quiet
    profiles.refresh()
    with role_store.database() as db:
        scan_text = role_store.active_scan_msg(db) if hasattr(role_store, 'active_scan_msg') else (
            (db.execute("SELECT v FROM meta WHERE k='scan'").fetchone() or [''])[0]
        )
    rows = profiles.available()
    eff_map = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
    return {'roles':[profiles.public(r, effective_quiet=eff_map.get(r['id'])) for r in rows],'scan':scan_text}

class RoleEdit(BaseModel):
    action: str
    name: StrictStr | None = None
    quiet_windows: list | None = None
    copy_to_pids: list[StrictStr] | None = None


@router.get('/role-catalog/recycle')
def recycle():
    return {'roles':[profiles.public(row) for row in profiles.recycled()]}


@router.post('/role-catalog/{pid}/manage')
def manage_role(pid:str, edit:RoleEdit):
    try:
        profiles.manage(pid, edit.action, edit.name, quiet_windows=edit.quiet_windows, copy_to_pids=edit.copy_to_pids)
    except KeyError:
        raise HTTPException(404,'角色不存在')
    except ValueError as exc:
        raise HTTPException(409,str(exc))
    return {'ok':True}


@router.get('/role-catalog/board')
def global_board(pid:str='',errors:bool=False):
    from module.role_board import overview
    if pid and not profiles.PATTERN.fullmatch(pid):raise HTTPException(400,'无效角色')
    return overview(pid,errors)

@router.post('/role-catalog/scan')
def scan():
    try:role_store.start_scan()
    except role_store.Issue as e:raise HTTPException(409,str(e))
    return {'ok':True}

def known(pid:str):
    try:return profiles.get(pid)
    except KeyError:raise HTTPException(404,'角色不在当前列表，请返回选择角色页或查看回收站')

api=APIRouter(prefix='/rp/{pid}',dependencies=[Depends(known)])
for path,method,handler in [
    ('/test','GET',native.script_test),('/script_menu','GET',native.script_menu),
    ('/home/test','GET',home_test),('/home/home_menu','GET',home_menu),
    ('/home/chinese_translate','PUT',chinese_translate),
    ('/home/additional_translate','GET',additional_translate)]:
    api.add_api_route(path,handler,methods=[method])
@api.get('/config_list')
def instance_list():return ['oas1']
@api.get('/config_all')
def instance_all():return ['template','oas1']
class AckBody(BaseModel):
    action: StrictStr = 'ack'
    resume: bool = False
    task: StrictStr | None = None
    notice_id: int | None = None
@api.post('/acknowledge')
def acknowledge(pid:str, body:AckBody | None = Body(default=None)):
    req = body or AckBody()
    try:profiles.acknowledge(pid, action=req.action, resume=req.resume, task=req.task, notice_id=req.notice_id)
    except ValueError as e:raise HTTPException(409,str(e))
    return {'ok':True}
@api.get('/diagnostic/{task}')
def diagnostic(pid:str, task:str):
    if not re.fullmatch(r'[A-Za-z0-9_]+', task):
        raise HTTPException(400,'无效任务名称')
    path=profiles.diagnostic_frame_path(pid,task)
    if not path.is_file():
        raise HTTPException(404,'暂无异常现场截图')
    return FileResponse(path,media_type='image/png',headers={'Cache-Control':'private, no-store'})
class ScheduleToggle(BaseModel):
    enabled: bool
@api.post('/schedule')
def set_schedule(pid:str, body:ScheduleToggle):
    # 列表页的调度开关用：与角色面板 WebSocket 起停走同一 profiles.set_enabled。
    # 有问题未核对时开启会被拒（409），先点核验再开。
    try:profiles.set_enabled(pid, body.enabled)
    except ValueError as e:raise HTTPException(409,str(e))
    return {'ok':True}


@api.post('/reauth/start')
def reauth_start(pid:str):
    from module import role_reauth
    try:return role_reauth.start_reauth(pid)
    except role_store.Issue as e:raise HTTPException(409,str(e))


@api.get('/reauth/status')
def reauth_status(pid:str):
    from module import role_reauth
    return role_reauth.get_status(pid)


@api.get('/reauth/qr')
def reauth_qr(pid:str, full:bool=False):
    from module import role_reauth
    path=role_reauth.qr_image_path(pid, full=full)
    if path is None:
        raise HTTPException(404,'暂无授权二维码')
    return FileResponse(path,media_type='image/png',headers={'Cache-Control':'private, no-store'})


@api.post('/reauth/refresh')
def reauth_refresh(pid:str):
    from module import role_reauth
    try:
        role_reauth.request_refresh(pid)
        return {'ok':True}
    except role_store.Issue as e:
        raise HTTPException(409,str(e))


@api.post('/reauth/cancel')
def reauth_cancel(pid:str):
    from module import role_reauth
    role_reauth.request_cancel(pid)
    return {'ok':True}


@api.post('/reauth/clear')
def reauth_clear(pid:str):
    from module import role_reauth
    return role_reauth.clear_manual(pid)
@api.get('/info')
def info(pid:str):
    from module import role_quiet
    rows = profiles.available()
    eff_map = role_quiet.effective_windows_by_role(rows, role_quiet.load_windows_map())
    row = next((r for r in rows if r['id'] == pid), None) or profiles.get(pid)
    return profiles.public(row, effective_quiet=eff_map.get(pid))

_I18N_PATH=Path('module/config/i18n/zh-CN.json')
_I18N_CACHE=(None,{})

def _read_zh_json():
    """读取并按修改时间缓存 zh-CN.json 基础译文字典。"""
    global _I18N_CACHE
    try:
        mtime=_I18N_PATH.stat().st_mtime_ns
    except OSError:
        return {}
    cached_mtime,cached_data=_I18N_CACHE
    if cached_mtime==mtime and cached_data:
        return cached_data
    try:
        raw=json.loads(_I18N_PATH.read_text(encoding='utf-8'))
    except Exception:
        return cached_data or {}
    data={str(k):str(v) for k,v in raw.items() if isinstance(k,str) and isinstance(v,str)} if isinstance(raw,dict) else {}
    _I18N_CACHE=(mtime,data)
    return data

async def _load_zh_i18n():
    """合并基础 zh-CN 译文与额外补充译文。"""
    merged=dict(_read_zh_json())
    try:
        extra=additional_translate()
        if inspect.isawaitable(extra):
            extra=await extra
        if isinstance(extra,dict):
            zh_extra=extra.get('zh-CN') or extra.get('zh_CN') or {}
            if isinstance(zh_extra,dict):
                for k,v in zh_extra.items():
                    if isinstance(k,str) and isinstance(v,str) and v:
                        merged[k]=v
    except Exception:
        pass
    return merged

@api.get('/i18n')
async def role_i18n(pid:str):
    return await _load_zh_i18n()

@api.get('/tasks_summary')
def tasks_summary(pid:str):
    cfg=Config(pid)
    menu={cat:list(tasks) for cat,tasks in cfg.gui_menu_list.items() if cat!='Overview' and tasks}
    summary_fn=getattr(profiles,'read_task_summaries',None) or getattr(profiles,'read_kekkai_summaries',None)
    task_sums=summary_fn(pid) if summary_fn else {}
    role_wins=[]
    try:
        from module import role_quiet
        rows=profiles.available()
        eff_map=role_quiet.effective_windows_by_role(rows,role_quiet.load_windows_map())
        role_wins=eff_map.get(pid,[])
    except Exception:
        role_wins=[]
    now_local=datetime.now()
    tasks={}
    for task_list in menu.values():
        for task in task_list:
            task_model=getattr(cfg.model,convert_to_underscore(task),None)
            sched=getattr(task_model,'scheduler',None) if task_model is not None else None
            if sched is not None:
                next_run_val=getattr(sched,'next_run',None)
                next_run_str=(
                    next_run_val.strftime('%Y-%m-%d %H:%M:%S')
                    if hasattr(next_run_val,'strftime')
                    else str(next_run_val or '')
                )
                priority_val=getattr(sched,'priority',None)
                entry={
                    'has_scheduler':True,
                    'enable':bool(getattr(sched,'enable',False)),
                    'next_run':next_run_str,
                    'priority':int(priority_val) if priority_val is not None else None,
                }
                if entry['enable'] and next_run_str and role_wins:
                    try:
                        from module import role_quiet
                        dt=datetime.fromisoformat(next_run_str)
                        eff_dt,q_def,q_label=role_quiet.project_task_due(dt,now_local,role_wins,task)
                        if q_def:
                            entry['effective_next_run']=eff_dt.strftime('%Y-%m-%d %H:%M:%S')
                            entry['quiet_label']=q_label
                    except Exception:
                        pass
            else:
                entry={'has_scheduler':False,'enable':None,'next_run':'','priority':None}
            if task in task_sums and task_sums[task][1]:
                entry['summary']=task_sums[task][1]
            tasks[task]=entry
    return {
        'server_now':datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'menu':menu,
        'tasks':tasks,
    }

def visible(task,group,key=None):
    if task=='script':
        if group in {'desktop','device'}:return False
        if group=='optimization' and key is not None:
            return key in {'screenshot_interval','combat_screenshot_interval','schedule_rule'}
    if task=='restart' and group=='login_character_config':return False
    return True
def form(pid,task):
    cfg=Config(pid)
    if not any(task in values for values in cfg.gui_menu_list.values()):
        raise HTTPException(404,'未知任务')
    data=cfg.model.script_task(task)
    return {g:[f for f in fields if visible(convert_to_underscore(task),g,f['name'])]
            for g,fields in data.items() if visible(convert_to_underscore(task),g)}

@api.get('/oas1/{task}/args')
def task_args(pid:str,task:str):return form(pid,task)

@api.put('/oas1/{task}/{group}/{argument}/value')
async def set_value(pid:str,task:str,group:str,argument:str,types:str,value:str):
    fields=form(pid,task).get(convert_to_underscore(group),[])
    if not any(f['name']==convert_to_underscore(argument) for f in fields):raise HTTPException(404,'此参数不属于该角色面板')
    return await native.script_task(pid,task,group,argument,types,value)

@api.put('/oas1/{task}/sync_next_run')
def sync_next(pid:str,task:str,target_dt:str=''):
    if 'scheduler' not in form(pid,task):raise HTTPException(400,'此模块没有定时任务')
    date=datetime.strptime(target_dt,'%Y-%m-%d %H:%M:%S') if target_dt else None
    Config(pid).task_delay(task=task,success=True,target=date)
    return True

class CopyTaskReq(BaseModel):
    targets: list[str]

@api.post('/oas1/{task}/copy_to')
def copy_task_to(pid:str,task:str,body:CopyTaskReq):
    targets=body.targets if body is not None else None
    if not isinstance(targets,list) or not targets:
        raise HTTPException(400,'请选择至少一个目标角色')
    src_form=form(pid,task)
    patch={}
    for grp,fields in src_form.items():
        if grp=='scheduler' or not fields:
            continue
        patch[grp]={f['name']:f['value'] for f in fields}
    if not patch:
        raise HTTPException(400,'该任务没有可复制的业务参数')
    task_key=convert_to_underscore(task)
    copied=[]
    skipped=[]
    for target_pid in targets:
        tpid=str(target_pid or '').strip()
        if not tpid or tpid==pid:
            continue
        try:
            profiles.get(tpid)
            profiles.copy_task_groups(tpid,task_key,patch)
            copied.append(tpid)
        except Exception as exc:
            skipped.append({'pid':tpid,'reason':str(exc)})
    return {'ok':True,'task':task,'copied':copied,'skipped':skipped,'groups':list(patch.keys())}

@api.get('/oas1/recent-log')
async def recent(pid:str):
    with role_store.database() as db:
        row=profiles.get(pid)
        history=list(db.execute('SELECT task,status,stamp FROM history WHERE a=? AND zone=? ORDER BY rowid DESC LIMIT 8',(row['account'],row['zone'])))
    header=' · '.join([row['zone'],row['name']])+'\n'
    header+='\n'.join(f"{local_stamp(x['stamp'])}  {x['task']}  {x['status']}" for x in history)+'\n\n'
    native_log=await native.recent_log(pid)
    return PlainTextResponse(readable(header+native_log.body.decode()),headers={'Cache-Control':'private, no-store'})

def schedule(pid,row):
    cfg=Config(pid);cfg.update_scheduler()
    entry=lambda t:{'name':t.command,'next_run':str(t.next_run)}
    return {'running':{'name':row['running'],'next_run':row['due']} if row['running'] else {},
            'pending':[entry(t) for t in cfg.pending_task if t.command!=row['running']],
            'waiting':[entry(t) for t in cfg.waiting_task]}

@api.websocket('/ws/oas1')
async def ws(websocket:WebSocket,pid:str):
    await websocket.accept()
    previous=None;log_file=None;offset=0
    try:
        while True:
            row=profiles.get(pid)
            stamp=(profiles.CONFIG/(pid+'.json')).stat().st_mtime_ns
            # 到期时需要刷新等待队列，即使配置文件未改。
            key=(stamp,row['enabled'],row['running'],row['problem'],int(datetime.now().timestamp())//5)
            if key!=previous:
                await websocket.send_json({'state':2 if row['problem'] else (1 if row['enabled'] else 0)})
                data=await asyncio.to_thread(schedule,pid,row)
                await websocket.send_json({'schedule':data});previous=key
            path=Path('log')/(datetime.now().strftime('%Y-%m-%d')+'_'+pid+'.txt')
            if path.is_file():
                if path!=log_file:offset=max(0,path.stat().st_size-3500);log_file=path
                with path.open('rb') as f:
                    f.seek(offset);chunk=f.read(16384);offset=f.tell()
                if chunk:await websocket.send_text(readable(chunk.decode(errors='replace').strip()))
            try:msg=await asyncio.wait_for(websocket.receive_text(),2)
            except asyncio.TimeoutError:continue
            if msg in {'start','stop'}:
                try:profiles.set_enabled(pid,msg=='start')
                except ValueError as e:await websocket.send_text(str(e))
            previous=None
    except (WebSocketDisconnect,RuntimeError,KeyError):pass
router.include_router(api)
