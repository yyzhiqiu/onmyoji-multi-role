# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import asyncio
from fastapi import APIRouter, Body, HTTPException

from module.logger import logger
from module.ocr.rpc import shutdown_ocr_server
from module.server.config_manager import ConfigManager
from module.server.i18n import I18n
from module.server.main_manager import MainManager, mm
from module.server.updater import Updater

home_app = APIRouter(
    prefix="/home",
    tags=["home"],
)


@home_app.get('/test')
async def home_test():
    return {'message': 'test'}


@home_app.get('/home_menu')
async def home_menu():
    return {'Home': [], 'Updater': [], 'Tool': []}


@home_app.post('/notify_test')
async def notify_test(setting: str, title: str, content: str):
    from module.notify.notify import Notifier
    try:
        def _send():
            notifier = Notifier(setting, True)
            try:
                return bool(notifier.push(title=title, content=content))
            finally:
                del notifier

        return await asyncio.to_thread(_send)
    except Exception as e:
        logger.exception(e)
        raise HTTPException(status_code=500, detail='Notification test failed')


@home_app.get('/kill_server')
async def kill_server():
    shutdown_ocr_server()
    MainManager.signal_kill_server = True
    await mm.shutdown()
    return 'success'


@home_app.get('/update_info')
async def update_info():
    try:
        def _load():
            updater = Updater()
            return {
                'is_update': updater.check_update(),
                'branch': updater.current_branch(),
                'current_commit': updater.current_commit(),
                'latest_commit': updater.latest_commit(),
                'commit': updater.get_commit(n=15),
            }

        return await asyncio.to_thread(_load)
    except Exception as e:
        logger.error(e)
        return None


@home_app.get('/execute_update')
async def execute_update():
    # 下拉仓库 -> 关闭所有脚本进程 -> 最后重启oasx
    try:
        updater = Updater()
        await asyncio.to_thread(updater.execute_pull)
    except Exception as e:
        logger.error(e)
    return '手动更新将会立即结束运行中的脚本服务, 最后你还需重启oasx'


@home_app.put('/chinese_translate')
async def chinese_translate(data: dict = Body(...)):
    try:
        await asyncio.to_thread(I18n.save_zh_cn, data)
    except Exception as e:
        logger.error(e)
        raise HTTPException(status_code=500, detail='Failed to save translation')
    return True


@home_app.get('/additional_translate')
async def additional_translate() -> dict:
    try:
        data = await asyncio.to_thread(I18n.load_additions)
        return data
    except Exception as e:
        logger.error(e)
    return {}


@home_app.get('/export_diagnostic')
async def export_diagnostic(config_name: str = ''):
    if config_name:
        try:
            ConfigManager.validate_config_name(config_name)
        except ValueError:
            raise HTTPException(status_code=400, detail='Invalid config name')
    from module.server.diagnostic import build_diagnostic_zip
    try:
        zip_path = await asyncio.to_thread(build_diagnostic_zip, config_name)
        return {'success': True, 'path': str(zip_path)}
    except Exception as e:
        logger.exception(e)
        return {'success': False, 'path': '', 'error': 'Diagnostic export failed'}
