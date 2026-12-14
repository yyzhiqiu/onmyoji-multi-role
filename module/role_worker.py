"""同一个日常到期后串行执行；只在账号身份核对成功后调用原任务。"""
from module import role_store as store
from module.exception import TaskEnd,RequestHumanTakeover
from module.logger import logger
from datetime import datetime
from types import SimpleNamespace

# 仅将已接入并验证调度回调的任务纳入轮转。其他 OAS 任务保留原语义。
SUPPORTED={'Delegation'}
def rotate(task,due,invoke,home,*,check=False):
    from module.role_vision import activate,frame,kind,RotationError
    with store.device_lock(wait=True):
        with store.database() as db:
            chosen=list(db.execute('SELECT t.id,t.login,t.label,r.zone,r.uid FROM acct t JOIN role r ON r.a=t.id AND r.zone=t.selected WHERE t.active AND t.present AND r.present ORDER BY t.rowid'))
        if not chosen:raise RequestHumanTakeover('没有启用轮换的账号，请先在「账号维护」选择区服')
        for a in chosen:
            row=(task,due,a['id'],a['zone'])
            with store.database() as db:
                h=db.execute('SELECT status FROM history WHERE task=? AND due=? AND a=? AND zone=?',row).fetchone()
                if h and h[0]=='完成':continue
                if h:raise RequestHumanTakeover('上次执行中断，请在「账号维护」核对后重试')
            logger.info(f"账号轮换 | {a['label']} · {a['zone']} | 核对身份")
            if kind(frame())=='other':home()
            name,uid=activate(a['login'],a['zone'],a['uid']);store.verified(a['id'],a['zone'],name,uid)
            # 先写保护点再执行。若进程崩溃，不自动重复可能已完成的消费操作。
            with store.database() as db:db.execute("INSERT INTO history(task,due,a,zone,status) VALUES(?,?,?,?,'待核对')",row)
            invoke()
            with store.database() as db:db.execute("UPDATE history SET status='完成',stamp=CURRENT_TIMESTAMP WHERE task=? AND due=? AND a=? AND zone=?",row)
            logger.info(f"账号轮换 | {a['label']} · {a['zone']} | 本轮完成")
            if kind(frame())=='other':home()
def run_daily(owner,command,task_class):
    from tasks.GameUi.game_ui import GameUi
    from tasks.GameUi.page import page_main
    from module.role_vision import RotationError
    original=owner.config.task_delay
    due=str(owner.config.task.next_run)
    delays=[]
    def run_one():
        before=len(delays)
        def delayed(task,*args,**kw):
            if task!=command:raise RequestHumanTakeover('任务试图改动其他调度，已暂停')
            delays.append(((task,*args),kw))
        owner.config.task_delay=delayed
        try:
            owner.device.stuck_record_clear();owner.device.click_record_clear()
            try:task_class(config=owner.config,device=owner.device).run()
            except TaskEnd:pass
            if len(delays)==before or delays[-1][1].get('success') is False:
                raise RequestHumanTakeover('此账号的日常未正常完成，请核对最近日志')
        finally:owner.config.task_delay=original
    def home():
        owner.device.stuck_record_clear();owner.device.click_record_clear()
        GameUi(owner.config,owner.device).goto_page(page_main)
    try:rotate(command,due,run_one,home)
    except (RotationError,store.Issue) as e:raise RequestHumanTakeover(str(e)) from e
    if delays:args,kwargs=delays[-1];original(*args,**kwargs)
    else:original(command,start_time=datetime.now(),success=True,server=True)
    raise TaskEnd
