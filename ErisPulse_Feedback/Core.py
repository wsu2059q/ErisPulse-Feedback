from ErisPulse import sdk
from ErisPulse.Core.Bases import BaseModule
from .logic import FeedbackLogic
from .registry import FeedbackCommandRegistry


class Main(BaseModule):
    
    min_sdk_version = "2.10.0"

    def __init__(self):
        self.sdk = sdk
        self.logger = sdk.logger.get_child("Feedback")
        self.config = self._load_config()
        
        # 初始化逻辑和命令注册
        self.logic = None
        self.registry = None
    
    @staticmethod
    def get_load_strategy():
        from ErisPulse.loaders import ModuleLoadStrategy
        return ModuleLoadStrategy(
            lazy_load=False,
            priority=0
        )
    
    async def on_load(self, event):
        self.logger.info("正在加载反馈系统模块...")
        
        # 初始化业务逻辑
        self.logic = FeedbackLogic(self.sdk, self.config)
        
        # 初始化命令注册
        self.registry = FeedbackCommandRegistry(self.logic)
        await self.registry.register_commands()
        
        self.logger.info("反馈系统模块加载完成")
        self.logger.info(f"命令: {self.registry.commands}")
        self.logger.info(f"默认类别: {self.config.get('default_categories', [])}")
    
    async def on_unload(self, event):
        self.logger.info("反馈系统模块正在卸载...")
        self.registry = None
        self.logic = None
        self.logger.info("反馈系统模块卸载完成")
    
    def _load_config(self):
        config = self.sdk.config.getConfig("Feedback", {})
        
        # 默认配置
        default_config = {
            "commands": ["提交反馈", "反馈列表", "修改状态", "反馈帮助", "设置反馈组", "导出数据", "导入数据", "编辑反馈"],
            "global_admins": [],
            "default_categories": ["功能", "优化", "建议", "bug"],
            "timeout": 60,
            "max_content_length": 500,
            "id_prefix": "#",
            "storage_prefix": "fb_",
            "page_size": 10
        }
        
        if not config:
            self.sdk.config.setConfig("Feedback", default_config)
            self.logger.info("已创建默认配置")
            return default_config
        
        # 合并缺失的默认项
        for key, value in default_config.items():
            if key not in config:
                config[key] = value
                self.logger.warning(f"配置项 {key} 未设置，使用默认值: {value}")
        
        self.sdk.config.setConfig("Feedback", config)
        self.logger.info("配置加载完成")
        return config