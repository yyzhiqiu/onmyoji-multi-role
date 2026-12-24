# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import re
from pathlib import Path

from module.logger import logger

CONFIG_NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


class ConfigManager:

    @staticmethod
    def validate_config_name(name: str) -> str:
        """Strictly validate a config identifier (no path separators, dots, or traversal)."""
        if not isinstance(name, str) or not CONFIG_NAME_RE.fullmatch(name):
            raise ValueError(f'Invalid config name: {name!r}')
        return name

    @staticmethod
    def resolve_config_path(name: str, *, config_dir: Path | None = None) -> Path:
        """Resolve a config name to a .json path guaranteed to stay inside config/."""
        ConfigManager.validate_config_name(name)
        base = (config_dir if config_dir is not None else (Path.cwd() / 'config')).resolve()
        candidate = (base / f'{name}.json').resolve()
        if not candidate.is_relative_to(base) or candidate.parent != base:
            raise ValueError(f'Config path escapes config directory: {name!r}')
        return candidate

    @staticmethod
    def all_script_files() -> list[str]:
        """
        获取所有的脚本文件 除了template
        :return: ['oas1', 'oas2']
        """
        config_path = (Path.cwd() / 'config').resolve()
        json_files = config_path.glob('*.json')
        result = []
        for json_file in json_files:
            if json_file.stem == 'template':
                continue
            if not CONFIG_NAME_RE.fullmatch(json_file.stem):
                continue
            result.append(json_file.stem)
        if len(result) == 0:
            # 如果没有脚本文件 则创建一个
            ConfigManager.copy(file='oas1', template='template')
            result.append('oas1')
        result.sort()
        return result

    @staticmethod
    def all_json_file() -> list:
        """
        获取所有的json文件
        :return: ['template', 'oas1', 'oas2']
        """
        config_path = (Path.cwd() / 'config').resolve()
        json_files = config_path.glob('*.json')
        result = []
        for json_file in json_files:
            if not CONFIG_NAME_RE.fullmatch(json_file.stem):
                continue
            if json_file.stem == 'template':
                result.insert(0, json_file.stem)
            else:
                result.append(json_file.stem)
        return result

    @staticmethod
    def read_config_text(name: str, *, config_dir: Path | None = None) -> str:
        """Safely read raw config JSON text after strict path-traversal checks."""
        file_path = ConfigManager.resolve_config_path(name, config_dir=config_dir)
        return file_path.read_text(encoding='utf-8')

    @staticmethod
    def copy(file: str, template: str = 'template', *, config_dir: Path | None = None) -> None:
        """
        复制一个配置文件
        :param file:  不带json后缀
        :param template: 模板名，不带json后缀
        :return:
        """
        if file == 'template':
            raise ValueError('Cannot overwrite template config')
        template_path = ConfigManager.resolve_config_path(template, config_dir=config_dir)
        file_path = ConfigManager.resolve_config_path(file, config_dir=config_dir)
        if not template_path.is_file():
            raise FileNotFoundError(f'{template}.json does not exist')
        if file_path.exists():
            logger.error(f'{file_path} already exists')
            return

        template_content = template_path.read_text(encoding='utf-8')
        file_path.write_text(template_content, encoding='utf-8')
        logger.info(f'copy {template_path} to {file_path}')

    @staticmethod
    def generate_script_name() -> str:
        """
        生成一个新的配置的名字
        :return:
        """
        all_script_files = ConfigManager.all_script_files()
        if not all_script_files:
            return 'oas1'

        script_numbers = []
        for script_file in all_script_files:
            match = re.search(r'\d+', script_file)
            if match:
                script_number = int(match.group())
                script_numbers.append(script_number)

        if not script_numbers:
            return 'oas1'
        script_numbers.sort()
        new_script_number = script_numbers[-1] + 1
        return f'oas{new_script_number}'

    @staticmethod
    def rename(old_name: str, new_name: str, *, config_dir: Path | None = None) -> bool:
        """
        重命名一个配置文件
        :param old_name: 旧的配置文件名称
        :param new_name: 新的配置文件名称
        :return: True or False
        """
        if old_name == 'template' or new_name == 'template':
            raise ValueError('Cannot rename template config')
        old_path = ConfigManager.resolve_config_path(old_name, config_dir=config_dir)
        new_path = ConfigManager.resolve_config_path(new_name, config_dir=config_dir)
        if not old_path.is_file():
            logger.error(f'{old_path} does not exist')
            return False
        if new_path.exists():
            logger.error(f'{new_path} already exists')
            return False
        try:
            old_path.rename(new_path)
            logger.info(f'rename {old_path} to {new_path}')
            return True
        except Exception as e:
            logger.error(f'rename {old_path} to {new_path} failed: {e}')
            return False

    @staticmethod
    def delete(file: str, *, config_dir: Path | None = None) -> bool:
        """
        删除一个配置文件
        :param file:  不带json后缀
        :return: True or False
        """
        if file == 'template':
            raise ValueError('Cannot delete template config')
        file_path = ConfigManager.resolve_config_path(file, config_dir=config_dir)
        if not file_path.is_file():
            logger.error(f'{file_path} does not exist')
            return False
        try:
            file_path.unlink()
            logger.info(f'delete {file_path}')
            return True
        except Exception as e:
            logger.error(f'delete {file_path} failed: {e}')
            return False
