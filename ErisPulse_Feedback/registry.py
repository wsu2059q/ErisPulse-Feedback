from ErisPulse.Core.Event import command
from .templates import FeedbackTemplates
import json


class FeedbackCommandRegistry:
    
    def __init__(self, logic):
        self.logic = logic
        self.templates = FeedbackTemplates()
        self._takumi_inst = None
        
        # 从配置获取命令
        config_commands = self.logic.config.get("commands", ["提交反馈", "反馈列表", "修改状态", "反馈帮助", "设置反馈组", "导出数据", "导入数据", "编辑反馈"])
        self.commands = {
            "submit": config_commands[0],
            "list": config_commands[1],
            "status": config_commands[2],
            "help": config_commands[3],
            "manage": config_commands[4],
            "export": config_commands[5] if len(config_commands) > 5 else "导出数据",
            "import": config_commands[6] if len(config_commands) > 6 else "导入数据",
            "edit": config_commands[7] if len(config_commands) > 7 else "编辑反馈"
        }
        
        # 取消关键词（用于自由文本输入步骤）
        self.cancel_keywords = ["取消", "cancel", "exit"]
        # 确认词（用于 _ask_confirm）
        self._yes_words = {"是", "yes", "y", "确认", "确定", "好", "ok", "对", "行"}
    
    @property
    def takumi(self):
        """懒加载 Takumi 模块（可选依赖，不可用时返回 None）"""
        if self._takumi_inst is None:
            inst = None
            try:
                inst = self.logic.sdk.module.get("Takumi")
            except Exception:
                inst = None
            if inst is None:
                inst = getattr(self.logic.sdk, "Takumi", None)
            self._takumi_inst = inst
        return self._takumi_inst

    # 图片渲染卡片外壳样式（浅色主题，白色卡片背景，避免透明底浮字）
    _CARD_CSS = """
    html, body { margin: 0; padding: 0; background: #ffffff; }
    .fb-card {
        background: #ffffff;
        padding: 4px;
        font-family: "Noto Sans SC", "Roboto", "Source Code Pro", sans-serif;
        color: #333333;
    }
    /* 折叠区块在截图里展开，并去掉默认三角箭头 */
    summary::-webkit-details-marker { display: none; }
    summary { list-style: none; }
    """

    def _render_image(self, html_body, width=720):
        """用 Takumi 把 HTML 渲染成 PNG（包一层卡片外壳），失败/不可用返回 None"""
        takumi = self.takumi
        if takumi is None or not hasattr(takumi, "render_html"):
            return None
        # 静态截图里 <details> 无法交互，统一展开为平铺
        flat_html = html_body.replace("<details>", "<details open>")
        # 包一层带背景/字体/圆角的卡片外壳，避免透明底浮字
        wrapped = f'<div class="fb-card">{flat_html}</div>'
        try:
            return takumi.render_html(
                wrapped, stylesheets=[self._CARD_CSS],
                width=width, height=None, lang="zh-CN",
            )
        except Exception as e:
            self.logic.logger.error(f"Takumi 渲染失败: {e}")
            return None

    async def send_message(self, event, message_dict, prefer_image=True):
        platform = event.get_platform()
        supported_methods = self.logic.sdk.adapter.list_sends(platform)
        
        # 优先：Takumi 把 html 渲染成图片（所有平台体验一致）
        if prefer_image and "Image" in supported_methods and "html" in message_dict:
            png = self._render_image(message_dict["html"])
            if png:
                try:
                    await event.reply(png, method="Image")
                    return
                except Exception as e:
                    self.logic.logger.warning(f"图片发送失败，回退文本: {e}")
        
        if "Html" in supported_methods and "html" in message_dict:
            await event.reply(message_dict["html"], method="Html")
        elif "Markdown" in supported_methods and "markdown" in message_dict:
            await event.reply(message_dict["markdown"], method="Markdown")
        else:
            # 纯文本模式
            text = message_dict.get("text", message_dict.get("html", message_dict.get("markdown", "")))
            await event.reply(text, method="Text")

    async def _silent_wait(self, event, timeout):
        """等待一条回复，超时/空内容静默返回 None（不发任何消息）"""
        reply = await event.wait_reply(timeout=timeout)
        if not reply:
            return None
        text = reply.get_text().strip()
        return text if text else None

    async def _ask_choice(self, event, msg_dict, options, timeout):
        """发送一条带选项的消息（渲染为图片），等待回复，返回选项索引(0-based)。
        支持回复序号(1/2/3)或选项文本；超时/无效静默返回 None。"""
        await self.send_message(event, msg_dict)
        text = await self._silent_wait(event, timeout)
        if text is None:
            return None
        low = text.strip().lower()
        for i, opt in enumerate(options):
            if text.strip() == str(i + 1) or low == opt.lower():
                return i
        return None

    async def _ask_confirm(self, event, msg_dict, timeout=30):
        """发送一条确认消息（渲染为图片），等待回复。
        肯定返回 True；否定/超时/无效静默返回 False。"""
        await self.send_message(event, msg_dict)
        text = await self._silent_wait(event, timeout)
        if text is None:
            return False
        return text.lower() in self._yes_words

    async def _ask_content(self, event, current_content, max_length, timeout=120):
        """询问反馈内容；返回内容字符串，或 None（静默退出/取消/超时）。
        内容超长/为空给一行简短提示（实质数据校验）。"""
        msg = self.templates.build_edit_content_prompt(current_content)
        await self.send_message(event, msg)
        content = await self._silent_wait(event, timeout)
        if content is None:
            return None
        if content.lower() in self.cancel_keywords:
            return None
        if len(content) > max_length:
            await event.reply(f"内容过长（超过{max_length}字），请重新操作")
            return None
        if not content:
            await event.reply("内容为空，请重新操作")
            return None
        return content

    def _get_group_config(self, group_data):
        if not group_data:
            return self._get_default_config()
        
        return group_data.get("config", self._get_default_config())
    
    def _get_default_config(self):
        return {
            "categories": self.logic.config.get("default_categories", ["功能", "优化", "建议", "bug"]),
            "timeout": self.logic.config.get("timeout", 60),
            "max_content_length": self.logic.config.get("max_content_length", 500),
            "id_prefix": self.logic.config.get("id_prefix", "#"),
            "page_size": self.logic.config.get("page_size", 10)
        }
    
    def _check_group(self, source_group_id):
        group_data = self.logic.group_manager.get_group_by_source(source_group_id)
        if not group_data:
            return None, self.templates.build_no_feedback_group()
        return group_data, None
    
    def _check_permission(self, group_data, user_id):
        if self.logic.is_global_admin(user_id):
            return True, None
        
        if self.logic.is_group_admin(group_data, user_id):
            return True, None
        
        return False, self.templates.build_error("权限不足", "只有管理员可以执行此操作")
    
    async def _send_status_notification(self, feedback_data: dict, old_status: str, new_status: str, operator_event):
        # 检查是否有平台信息和源群聊ID
        source_platform = feedback_data.get("platform")
        source_group_id = feedback_data.get("source_group_id")
        
        if not source_platform or not source_group_id:
            self.logic.logger.warning(
                f"无法发送状态变更通知：缺少平台信息或群聊ID "
                f"(platform={source_platform}, source_group_id={source_group_id})"
            )
            return
        
        try:
            # 获取目标平台的适配器
            adapter = self.logic.sdk.adapter.get(source_platform)
            
            if not adapter:
                self.logic.logger.warning(f"无法获取平台适配器: {source_platform}")
                return
            
            # 生成通知消息
            operator_nickname = operator_event.get_user_nickname() or "管理员"
            notification_msg = self.templates.build_status_change_notification(
                feedback_data, old_status, new_status, operator_nickname
            )
            
            # 根据平台支持的发送方法选择
            supported_methods = self.logic.sdk.adapter.list_sends(source_platform)
            
            # 优先：Takumi 渲染图片
            if "Image" in supported_methods and "html" in notification_msg:
                png = self._render_image(notification_msg["html"])
                if png:
                    try:
                        await adapter.Send.To("group", source_group_id).Image(png)
                    except Exception as e:
                        self.logic.logger.warning(f"通知图片发送失败，回退文本: {e}")
                    else:
                        self.logic.logger.info(
                            f"已发送状态变更通知到 {source_platform} 平台群聊 {source_group_id} "
                            f"(反馈: {feedback_data['id']}, {old_status} -> {new_status})"
                        )
                        return
            
            # 回退：Html → Markdown → Text
            if "Html" in supported_methods and "html" in notification_msg:
                await adapter.Send.To("group", source_group_id).Html(notification_msg["html"])
            elif "Markdown" in supported_methods and "markdown" in notification_msg:
                await adapter.Send.To("group", source_group_id).Markdown(notification_msg["markdown"])
            else:
                # 使用纯文本
                text = notification_msg.get("text", notification_msg.get("html", notification_msg.get("markdown", "")))
                await adapter.Send.To("group", source_group_id).Text(text)
            
            self.logic.logger.info(
                f"已发送状态变更通知到 {source_platform} 平台群聊 {source_group_id} "
                f"(反馈: {feedback_data['id']}, {old_status} -> {new_status})"
            )
            
        except Exception as e:
            self.logic.logger.error(
                f"发送状态变更通知失败: {e}",
                exc_info=True
            )
    
    async def register_commands(self):
        
        # ==================== 用户命令 ====================
        
        @command(self.commands["submit"], help="提交反馈")
        async def feedback_command(event):
            # 检查群聊是否有反馈组
            group_data, error_msg = self._check_group(event.get_group_id())
            if error_msg:
                await self.send_message(event, error_msg)
                return
            
            config = self._get_group_config(group_data)
            feedback_group_id = group_data["id"]
            
            # 第一步：选择类别（静默，无效/超时直接退出）
            categories = config["categories"]
            choice = await self._ask_choice(
                event, self.templates.build_category_selection(categories),
                categories, config["timeout"]
            )
            if choice is None:
                return
            category = categories[choice]
            
            # 第二步：输入内容
            msg = self.templates.build_content_prompt(category, config["max_content_length"])
            await self.send_message(event, msg)
            content = await self._silent_wait(event, 120)
            if content is None:
                return
            
            # 取消则静默退出
            if content.lower() in self.cancel_keywords:
                return
            
            # 内容长度/为空：仅保留一行简短提示（实质数据校验）
            if len(content) > config["max_content_length"]:
                await event.reply(f"内容过长（超过{config['max_content_length']}字），请重新使用 /{self.commands['submit']} 提交")
                return
            if not content:
                await event.reply("内容为空，请重新使用 /{} 提交".format(self.commands['submit']))
                return
            
            # 提交反馈
            feedback_manager = self.logic.get_feedback_manager(feedback_group_id)
            success, result = feedback_manager.submit_feedback(
                feedback_group_id,
                event.get_group_id(),
                event.get_user_id(),
                event.get_user_nickname() or "未知用户",
                category,
                content,
                config,
                event.get_platform()
            )
            
            if not success:
                msg = self.templates.build_error("提交失败", result)
                await self.send_message(event, msg)
                return
            
            # 发送成功消息
            msg = self.templates.build_success(result, category)
            await self.send_message(event, msg)
        
        @command(self.commands["list"], help="查看反馈列表")
        async def feedback_list_command(event):
            # 检查群聊是否有反馈组
            group_data, error_msg = self._check_group(event.get_group_id())
            if error_msg:
                await self.send_message(event, error_msg)
                return

            config = self._get_group_config(group_data)
            feedback_group_id = group_data["id"]

            # 获取所有反馈
            feedback_manager = self.logic.get_feedback_manager(feedback_group_id)
            all_feedbacks = feedback_manager.list_all_feedbacks(feedback_group_id)

            if not all_feedbacks:
                msg = {
                    "html": """
<div style="padding: 30px; border-radius: 8px; text-align: center;">
    <div style="color: #333; font-size: 16px; font-weight: bold; margin-bottom: 8px;">暂无反馈</div>
    <div style="color: #666; font-size: 14px;">还没有任何反馈提交</div>
</div>""",
                    "markdown": "**暂无反馈**\n\n还没有任何反馈提交",
                    "text": "暂无反馈\n\n还没有任何反馈提交"
                }
                await self.send_message(event, msg)
                return

            page = 1
            page_size = config.get("page_size", 10)

            conv = event.conversation(timeout=config["timeout"])

            while conv.is_active:
                msg = self.templates.build_feedback_list(
                    all_feedbacks, config["categories"],
                    page=page, page_size=page_size,
                )
                await self.send_message(event, msg)
                total_pages = msg.get("total_pages", 1)

                reply = await conv.wait()
                if reply is None or not conv.is_active:
                    return

                text = reply.get_text().strip()
                low = text.lower()

                # 取消 / 无法识别的输入 → 静默退出
                if low in self.cancel_keywords:
                    conv.stop()
                    return
                elif low in ("下一页", "next", "+", "下"):
                    new_page = page + 1
                elif low in ("上一页", "prev", "-", "上"):
                    new_page = page - 1
                elif low in ("首页", "first"):
                    new_page = 1
                elif low in ("末页", "last", "尾页"):
                    new_page = total_pages
                else:
                    try:
                        new_page = int(text)
                    except ValueError:
                        conv.stop()
                        return

                # 页码越界 → 静默退出
                if new_page < 1 or new_page > total_pages:
                    conv.stop()
                    return

                page = new_page
        
        @command(self.commands["status"], help="修改反馈状态（提交者或管理员）")
        async def feedback_status_command(event):
            user_id = event.get_user_id()
            
            # 检查群聊是否有反馈组
            group_data, error_msg = self._check_group(event.get_group_id())
            if error_msg:
                await self.send_message(event, error_msg)
                return
            
            config = self._get_group_config(group_data)
            feedback_group_id = group_data["id"]
            feedback_manager = self.logic.get_feedback_manager(feedback_group_id)
            
            # 权限前置检查（维护者及以上）
            if not self.logic.can_modify_status(group_data, user_id):
                msg = self.templates.build_error("权限不足", "仅维护者、管理员或创建者可修改状态")
                await self.send_message(event, msg)
                return
            
            # 获取待处理和处理中的反馈
            all_feedbacks = feedback_manager.list_all_feedbacks(feedback_group_id)
            pending_items = [f for f in all_feedbacks if f["status"] == "pending"]
            processing_items = [f for f in all_feedbacks if f["status"] == "processing"]
            
            # 如果没有可以修改的反馈
            if not pending_items and not processing_items:
                msg = {
                    "html": """
<div style="padding: 12px; border-radius: 8px; text-align: center;">
    <div style="color: #666; font-size: 14px;">暂无待处理或处理中的反馈</div>
</div>""",
                    "markdown": "**暂无待处理或处理中的反馈**",
                    "text": "暂无待处理或处理中的反馈"
                }
                await self.send_message(event, msg)
                return
            
            # 构建快速选择菜单
            id_prefix = config["id_prefix"]
            sel_msg = self.templates.build_quick_feedback_selection(pending_items, processing_items, id_prefix)
            await self.send_message(event, sel_msg)
            quick_items = sel_msg.get("items", [])
            
            # 等待用户输入（序号 1-4 或反馈ID），无效/超时静默退出
            user_input = await self._silent_wait(event, config["timeout"])
            if user_input is None:
                return
            
            # 解析输入：序号 → 快速选择项；否则视为反馈ID
            feedback_id = None
            try:
                index = int(user_input)
                if 1 <= index <= len(quick_items):
                    feedback_id = quick_items[index - 1]["id"]
            except ValueError:
                feedback_id = user_input
            
            if not feedback_id:
                return
            
            # 验证反馈是否存在（不存在静默退出）
            feedback_data = feedback_manager.get_feedback(feedback_group_id, feedback_id)
            if not feedback_data:
                return
            
            # 显示当前反馈的详细信息
            msg = self.templates.build_feedback_detail_for_status(feedback_data)
            await self.send_message(event, msg)
            
            # 第二步：选择新状态（静默，无效/超时直接退出）
            status_options = ["待处理", "处理中", "已完成", "搁置"]
            status_choice = await self._ask_choice(
                event, self.templates.build_status_selection(),
                status_options, config["timeout"]
            )
            if status_choice is None:
                return
            new_status = ["pending", "processing", "completed", "rejected"][status_choice]
            
            current_status = feedback_data["status"]
            
            # 状态未变化 → 静默退出
            if new_status == current_status:
                return
            
            # 第三步：确认操作（静默，否定/超时直接退出）
            current_status_text = self.templates.STATUS_MAP.get(current_status, current_status)
            new_status_text = self.templates.STATUS_MAP.get(new_status, new_status)
            confirmed = await self._ask_confirm(
                event,
                self.templates.build_status_confirm(feedback_id, current_status_text, new_status_text),
                timeout=30
            )
            if not confirmed:
                return
            
            update_result = feedback_manager.update_feedback_status(feedback_group_id, feedback_id, new_status)
            if update_result:
                old_status, feedback_data = update_result
                msg = self.templates.build_status_update_success(feedback_id, old_status, new_status)
                await self.send_message(event, msg)
                
                # 发送通知到原始群聊（跨平台推送）
                await self._send_status_notification(feedback_data, old_status, new_status, event)
        
        @command(self.commands["help"], help="查看反馈系统帮助")
        async def feedback_help_command(event):
            msg = self.templates.build_help(self.commands, 
                self.logic.config.get("default_categories", ["功能", "优化", "建议", "bug"]))
            await self.send_message(event, msg)
        
        @command(self.commands["manage"], help="设置反馈组")
        async def manage_feedback_group_command(event):
            user_id = event.get_user_id()
            source_group_id = event.get_group_id()
            
            # 检查当前群是否有反馈组
            group_data = self.logic.group_manager.get_group_by_source(source_group_id)
            has_group = group_data is not None
            group_name = group_data["name"] if has_group else None
            
            # 显示管理菜单 + 选择（一条消息含全部选项，静默退出）
            options = [
                "创建新的反馈组",
                "加入现有反馈组",
                "查看反馈组信息",
                "配置反馈组",
                "退出反馈组",
                "解散反馈组",
            ]
            choice = await self._ask_choice(
                event, self.templates.build_manage_menu(has_group, group_name),
                options, 60
            )
            if choice is None:
                return
            
            # 操作1: 创建新的反馈组
            if choice == 0:
                await self._handle_create_group(event, user_id, source_group_id)
            elif choice == 1:
                await self._handle_join_group(event, user_id, source_group_id)
            elif choice == 2:
                await self._handle_view_group_info(event, source_group_id)
            elif choice == 3:
                await self._handle_configure_group(event, user_id, source_group_id)
            elif choice == 4:
                await self._handle_exit_group(event, user_id, source_group_id)
            elif choice == 5:
                await self._handle_dissolve_group(event, user_id, source_group_id)
        
        @command(self.commands["export"], help="导出反馈数据")
        async def export_data_command(event):
            # 检查群聊是否有反馈组
            group_data, error_msg = self._check_group(event.get_group_id())
            if error_msg:
                await self.send_message(event, error_msg)
                return
            
            feedback_group_id = group_data["id"]
            
            # 获取所有反馈
            feedback_manager = self.logic.get_feedback_manager(feedback_group_id)
            all_feedbacks = feedback_manager.list_all_feedbacks(feedback_group_id)
            
            # 构建JSON数据
            json_data = self.templates.build_export_data(group_data, all_feedbacks)
            
            # 先发送提示消息
            html = f"""
<div style="padding: 12px; border-radius: 8px;">
    <div style="color: #2e7d32; font-size: 16px; font-weight: bold; margin-bottom: 8px;">数据导出成功</div>
    <div style="font-size: 13px; margin-bottom: 8px;">
        反馈组: {group_data['name']}<br>
        反馈数量: {len(all_feedbacks)} 条
    </div>
    <div style="padding: 10px; background: rgba(76, 175, 80, 0.1); border-radius: 6px;">
        <div style="font-size: 12px; margin-bottom: 4px;">JSON 数据</div>
        <div style="font-size: 11px; color: #666;">下一条消息包含完整的JSON数据，请保存好用于后续导入</div>
    </div>
</div>"""
            
            markdown = f"""**数据导出成功**

反馈组: {group_data['name']}
反馈数量: {len(all_feedbacks)} 条

**JSON 数据**
下一条消息包含完整的JSON数据，请保存好用于后续导入"""
            
            text = f"""数据导出成功

反馈组: {group_data['name']}
反馈数量: {len(all_feedbacks)} 条

JSON 数据
下一条消息包含完整的JSON数据，请保存好用于后续导入"""
            
            await self.send_message(event, {"html": html, "markdown": markdown, "text": text})
            
            # 发送JSON数据（使用纯文本方式）
            await event.reply(json_data, method="Text")
        
        @command(self.commands["import"], help="导入反馈数据（仅管理员）")
        async def import_data_command(event):
            user_id = event.get_user_id()
            
            # 检查群聊是否有反馈组
            group_data, error_msg = self._check_group(event.get_group_id())
            if error_msg:
                await self.send_message(event, error_msg)
                return
            
            # 检查权限（只有管理员可以导入）
            has_permission, error_msg = self._check_permission(group_data, user_id)
            if not has_permission:
                await self.send_message(event, error_msg)
                return
            
            feedback_group_id = group_data["id"]
            feedback_manager = self.logic.get_feedback_manager(feedback_group_id)
            
            # 第一步：输入JSON数据（静默，超时/取消直接退出）
            msg = self.templates.build_import_prompt()
            await self.send_message(event, msg)
            json_text = await self._silent_wait(event, 120)
            if json_text is None:
                return
            if json_text.lower() in self.cancel_keywords:
                return
            
            # 解析JSON（格式不符静默退出）
            try:
                import_data = json.loads(json_text)
            except json.JSONDecodeError:
                return
            if not isinstance(import_data, dict) or "feedbacks" not in import_data:
                return
            feedbacks_to_import = import_data["feedbacks"]
            if not isinstance(feedbacks_to_import, list) or len(feedbacks_to_import) == 0:
                return
            
            # 第二步：选择导入模式（静默，无效/超时直接退出）
            mode_choice = await self._ask_choice(
                event, self.templates.build_import_mode_selection(),
                ["覆盖模式", "合并模式"], 60
            )
            if mode_choice is None:
                return
            import_mode = "overwrite" if mode_choice == 0 else "merge"
            
            # 第三步：确认导入（静默，否定/超时直接退出）
            confirmed = await self._ask_confirm(
                event,
                self.templates.build_import_confirm(import_mode, len(feedbacks_to_import)),
                timeout=30
            )
            if not confirmed:
                return
            
            # 执行导入
            success, message, imported_count = feedback_manager.import_feedbacks(
                feedback_group_id,
                feedbacks_to_import,
                import_mode
            )
            
            if not success:
                msg = self.templates.build_import_error(message)
                await self.send_message(event, msg)
                return
            
            msg = self.templates.build_import_success(imported_count, import_mode)
            await self.send_message(event, msg)
        
        @command(self.commands["edit"], help="编辑自己的反馈")
        async def edit_feedback_command(event):
            user_id = event.get_user_id()
            
            # 检查群聊是否有反馈组
            group_data, error_msg = self._check_group(event.get_group_id())
            if error_msg:
                await self.send_message(event, error_msg)
                return
            
            config = self._get_group_config(group_data)
            feedback_group_id = group_data["id"]
            feedback_manager = self.logic.get_feedback_manager(feedback_group_id)
            
            # 获取当前用户提交的反馈
            all_feedbacks = feedback_manager.list_all_feedbacks(feedback_group_id)
            user_feedbacks = [f for f in all_feedbacks if f["user_id"] == user_id]
            
            status_priority = {"pending": 0, "processing": 1, "completed": 2, "rejected": 3}
            user_feedbacks.sort(key=lambda f: status_priority.get(f["status"], 99))
            
            if not user_feedbacks:
                msg = self.templates.build_error("无反馈", "你还没有提交过任何反馈")
                await self.send_message(event, msg)
                return
            
            # 显示用户的反馈列表
            msg = self.templates.build_user_feedback_list(user_feedbacks)
            await self.send_message(event, msg)
            
            # 等待用户选择反馈（序号或ID），无效/超时静默退出
            user_input = await self._silent_wait(event, config["timeout"])
            if user_input is None:
                return
            
            feedback_id = None
            try:
                index = int(user_input) - 1
                if 0 <= index < len(user_feedbacks):
                    feedback_id = user_feedbacks[index]["id"]
            except ValueError:
                feedback_id = user_input
            if not feedback_id:
                return
            
            # 获取反馈详情（不存在静默退出）
            feedback_data = feedback_manager.get_feedback(feedback_group_id, feedback_id)
            if not feedback_data:
                return
            
            # 权限/状态校验不符 → 静默退出
            if feedback_data["user_id"] != user_id:
                return
            if feedback_data["status"] != "pending":
                return
            
            # 显示当前反馈详情
            msg = self.templates.build_feedback_detail_for_edit(feedback_data)
            await self.send_message(event, msg)
            
            # 构造编辑选项（一条消息含选项，静默退出）
            # 模板固定显示两项；普通用户选「类别和内容」时会回退为仅改内容
            can_edit_cat = self.logic.can_edit_feedback(group_data, user_id, feedback_data)
            edit_options = ["类别和内容（一起修改）", "仅修改内容"]
            edit_choice = await self._ask_choice(
                event, self.templates.build_edit_choice(),
                edit_options, config["timeout"]
            )
            if edit_choice is None:
                return
            
            # 解析实际选择（普通用户即使选 0 也只改内容）
            do_edit_cat = can_edit_cat and edit_choice == 0
            
            updates = {}
            if do_edit_cat:
                # 选择新类别（静默）
                cat_choice = await self._ask_choice(
                    event, self.templates.build_category_selection(config["categories"]),
                    config["categories"], config["timeout"]
                )
                if cat_choice is None:
                    return
                updates["category"] = config["categories"][cat_choice]
            
            # 输入新内容
            new_content = await self._ask_content(
                event, feedback_data["content"], config["max_content_length"]
            )
            if new_content is None:
                return
            updates["content"] = new_content
            
            feedback_manager.update_feedback(feedback_group_id, feedback_id, updates)
            msg = self.templates.build_edit_success(feedback_id)
            await self.send_message(event, msg)
        
        # 注册全局管理员命令（仅注册一次）
        await self.register_global_admin_commands()
    
    async def _handle_member_management(self, event, user_id, source_group_id):
        group_data = self.logic.group_manager.get_group_by_source(source_group_id)
        
        if not group_data:
            msg = self.templates.build_error("无反馈组", "当前群未加入任何反馈组")
            await self.send_message(event, msg)
            return
        
        creator_id = group_data.get("creator_id")
        if user_id != creator_id:
            msg = self.templates.build_error("权限不足", "只有创建者可以管理成员")
            await self.send_message(event, msg)
            return
        
        # 选择操作（一条消息含选项，静默退出）
        mm_options = ["添加管理员", "移除管理员", "添加维护者", "移除维护者", "查看成员列表"]
        choice = await self._ask_choice(
            event, self.templates.build_member_management_menu(),
            mm_options, 60
        )
        if choice is None:
            return
        
        group_id = group_data["id"]
        
        # 添加管理员
        if choice == 0:
            await self.send_message(event, self.templates.build_add_member_prompt("管理员"))
            input_text = await self._silent_wait(event, 60)
            if input_text is None or input_text.lower() in self.cancel_keywords:
                return
            new_ids = [uid.strip() for uid in input_text.split(",") if uid.strip()]
            if not new_ids:
                return
            success_ids, fail_ids = [], []
            for uid in new_ids:
                ok, _msg = self.logic.group_manager.add_admin(group_id, uid)
                (success_ids if ok else fail_ids).append(uid)
            await self.send_message(event, self._build_batch_result("管理员", success_ids, fail_ids, add=True))
        
        # 移除管理员
        elif choice == 1:
            admin_ids = group_data.get("admin_ids", [])
            if not admin_ids:
                await self.send_message(event, self.templates.build_error("无管理员", "当前没有管理员可移除"))
                return
            await self.send_message(event, self.templates.build_remove_member_prompt("管理员", admin_ids))
            input_text = await self._silent_wait(event, 60)
            if input_text is None:
                return
            remove_ids = self._parse_member_input(input_text, admin_ids)
            if not remove_ids:
                return
            success_ids = [rid for rid in remove_ids if self.logic.group_manager.remove_admin(group_id, rid)[0]]
            await self.send_message(event, self.templates.build_member_removed("管理员", ", ".join(success_ids)))
        
        # 添加维护者
        elif choice == 2:
            await self.send_message(event, self.templates.build_add_member_prompt("维护者"))
            input_text = await self._silent_wait(event, 60)
            if input_text is None or input_text.lower() in self.cancel_keywords:
                return
            new_ids = [uid.strip() for uid in input_text.split(",") if uid.strip()]
            if not new_ids:
                return
            success_ids, fail_ids = [], []
            for uid in new_ids:
                ok, _msg = self.logic.group_manager.add_maintainer(group_id, uid)
                (success_ids if ok else fail_ids).append(uid)
            await self.send_message(event, self._build_batch_result("维护者", success_ids, fail_ids, add=True))
        
        # 移除维护者
        elif choice == 3:
            maintainer_ids = group_data.get("maintainer_ids", [])
            if not maintainer_ids:
                await self.send_message(event, self.templates.build_error("无维护者", "当前没有维护者可移除"))
                return
            await self.send_message(event, self.templates.build_remove_member_prompt("维护者", maintainer_ids))
            input_text = await self._silent_wait(event, 60)
            if input_text is None:
                return
            remove_ids = self._parse_member_input(input_text, maintainer_ids)
            if not remove_ids:
                return
            success_ids = [rid for rid in remove_ids if self.logic.group_manager.remove_maintainer(group_id, rid)[0]]
            await self.send_message(event, self.templates.build_member_removed("维护者", ", ".join(success_ids)))
        
        # 查看成员列表
        elif choice == 4:
            group_data = self.logic.group_manager.get_group_by_source(source_group_id)
            await self.send_message(event, self.templates.build_member_list(group_data))

    @staticmethod
    def _parse_member_input(input_text, member_ids):
        """解析成员输入：支持序号(1,2,3)、ID、或混合（逗号分隔）"""
        remove_ids = []
        for part in input_text.split(","):
            part = part.strip()
            try:
                index = int(part) - 1
                if 0 <= index < len(member_ids):
                    remove_ids.append(member_ids[index])
            except ValueError:
                if part in member_ids:
                    remove_ids.append(part)
        return remove_ids

    @staticmethod
    def _build_batch_result(member_type, success_ids, fail_ids, add=True):
        """构建批量添加/移除成员的结果消息"""
        verb = "添加" if add else "移除"
        if success_ids and not fail_ids:
            if add:
                from .templates import FeedbackTemplates
                return FeedbackTemplates.build_member_added(member_type, ", ".join(success_ids))
            return FeedbackTemplates.build_member_removed(member_type, ", ".join(success_ids))
        if success_ids and fail_ids:
            return {
                "html": f"""<div style="padding: 16px; border-radius: 8px; text-align: center;">
                    <div style="color: #2e7d32; font-size: 16px; font-weight: bold; margin-bottom: 12px;">部分{member_type}{verb}成功</div>
                    <div style="font-size: 14px; margin-bottom: 8px;">成功: {', '.join(success_ids)}</div>
                    <div style="font-size: 12px; color: #b71c1c;">失败: {', '.join(fail_ids)}</div>
                </div>""",
                "markdown": f"**部分{member_type}{verb}成功**\n\n成功: {', '.join(success_ids)}\n\n失败: {', '.join(fail_ids)}",
                "text": f"部分{member_type}{verb}成功\n\n成功: {', '.join(success_ids)}\n失败: {', '.join(fail_ids)}"
            }
        return FeedbackTemplates.build_error(f"{verb}失败", "; ".join(fail_ids)) if not add else FeedbackTemplates.build_error("添加失败", "; ".join(fail_ids))
    
    async def _handle_create_group(self, event, user_id, source_group_id):
        # 检查当前群是否已有反馈组
        existing_group = self.logic.group_manager.get_group_by_source(source_group_id)
        if existing_group:
            msg = self.templates.build_error("反馈组已存在", 
                f"当前群已加入反馈组: {existing_group['name']}。如需更换，请先联系管理员")
            await self.send_message(event, msg)
            return
        
        # 提示输入组名（静默，超时/取消/空直接退出）
        msg = self.templates.build_create_group_prompt()
        await self.send_message(event, msg)
        group_name = await self._silent_wait(event, 60)
        if group_name is None or group_name.lower() in self.cancel_keywords or not group_name:
            return
        
        # 创建反馈组
        default_config = self._get_default_config()
        group_id = self.logic.group_manager.create_group(
            group_name,
            user_id,
            source_group_id,
            default_config
        )
        
        msg = self.templates.build_group_created(group_id, group_name)
        await self.send_message(event, msg)
    
    async def _handle_join_group(self, event, user_id, source_group_id):
        # 检查当前群是否已有反馈组
        existing_group = self.logic.group_manager.get_group_by_source(source_group_id)
        if existing_group:
            msg = self.templates.build_error("反馈组已存在", 
                f"当前群已加入反馈组: {existing_group['name']}")
            await self.send_message(event, msg)
            return
        
        # 提示输入反馈组ID（静默，超时/空直接退出）
        msg = self.templates.build_join_group_prompt()
        await self.send_message(event, msg)
        target_group_id = await self._silent_wait(event, 60)
        if target_group_id is None or not target_group_id:
            return
        
        # 反馈组不存在 → 静默退出
        group_data = self.logic.group_manager.get_group(target_group_id)
        if not group_data:
            return
        
        # 权限不符 → 静默退出
        creator_id = group_data.get("creator_id")
        admin_ids = group_data.get("admin_ids", [])
        if user_id != creator_id and user_id not in admin_ids:
            return
        
        # 添加群聊到反馈组
        success, message = self.logic.group_manager.add_group_to_feedback_group(
            target_group_id,
            source_group_id,
            user_id
        )
        
        if not success:
            msg = self.templates.build_error("操作失败", message)
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_group_joined(target_group_id, group_data["name"])
        await self.send_message(event, msg)
    
    async def _handle_view_group_info(self, event, source_group_id):
        group_data = self.logic.group_manager.get_group_by_source(source_group_id)
        
        if not group_data:
            msg = self.templates.build_error("无反馈组", "当前群未加入任何反馈组")
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_group_info(group_data)
        await self.send_message(event, msg)
    
    async def _handle_configure_group(self, event, user_id, source_group_id):
        group_data = self.logic.group_manager.get_group_by_source(source_group_id)
        
        if not group_data:
            msg = self.templates.build_error("无反馈组", "当前群未加入任何反馈组")
            await self.send_message(event, msg)
            return
        
        # 检查权限：只有反馈组创建者或管理员可以配置
        creator_id = group_data.get("creator_id")
        admin_ids = group_data.get("admin_ids", [])
        if user_id != creator_id and user_id not in admin_ids:
            msg = self.templates.build_error("权限不足", 
                "只有反馈组的创建者或管理员才能配置反馈组")
            await self.send_message(event, msg)
            return
        
        # 显示配置菜单 + 选择（一条消息含选项，静默退出）
        config_options = ["反馈类别", "超时时间", "内容最大长度", "反馈ID前缀", "列表每页条数", "成员管理"]
        choice = await self._ask_choice(
            event, self.templates.build_config_menu(group_data),
            config_options, 60
        )
        if choice is None:
            return

        # 成员管理单独处理
        if choice == 5:
            await self._handle_member_management(event, user_id, source_group_id)
            return

        # 配置类型映射
        config_keys = ["categories", "timeout", "max_content_length", "id_prefix", "page_size"]
        config_key = config_keys[choice]
        current_value = group_data["config"].get(config_key)
        
        # 提示输入新值（静默，超时/空直接退出）
        # 使用与模板 prompts 字典匹配的短标签
        config_short_labels = ["类别", "超时", "长度", "前缀", "页数"]
        msg = self.templates.build_config_input_prompt(config_short_labels[choice], current_value)
        await self.send_message(event, msg)
        new_value = await self._silent_wait(event, 60)
        if new_value is None or not new_value:
            return

        # 处理配置更新（格式不符静默退出）
        config_updates = {}
        if config_key == "categories":
            categories = [cat.strip() for cat in new_value.split(",") if cat.strip()]
            if not categories:
                return
            config_updates["categories"] = categories
        elif config_key == "timeout":
            try:
                t = int(new_value)
            except ValueError:
                return
            if not (10 <= t <= 300):
                return
            config_updates["timeout"] = t
        elif config_key == "max_content_length":
            try:
                ml = int(new_value)
            except ValueError:
                return
            if not (10 <= ml <= 2000):
                return
            config_updates["max_content_length"] = ml
        elif config_key == "id_prefix":
            config_updates["id_prefix"] = new_value
        elif config_key == "page_size":
            try:
                ps = int(new_value)
            except ValueError:
                return
            if not (1 <= ps <= 20):
                return
            config_updates["page_size"] = ps
        
        # 更新配置
        success, message = self.logic.group_manager.update_group_config(
            group_data["id"],
            config_updates,
            user_id
        )
        
        if not success:
            msg = self.templates.build_error("操作失败", message)
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_config_updated()
        await self.send_message(event, msg)
    
    async def _handle_dissolve_group(self, event, user_id, source_group_id):
        group_data = self.logic.group_manager.get_group_by_source(source_group_id)
        
        if not group_data:
            msg = self.templates.build_error("无反馈组", "当前群未加入任何反馈组")
            await self.send_message(event, msg)
            return
        
        # 检查权限：必须是创建者
        creator_id = group_data.get("creator_id")
        if user_id != creator_id:
            msg = self.templates.build_error("权限不足", 
                "只有反馈组创建者才能解散反馈组")
            await self.send_message(event, msg)
            return
        
        # 确认操作（一条消息，静默退出）
        confirmed = await self._ask_confirm(
            event, self.templates.build_dissolve_confirm(group_data["name"], group_data["id"]),
            timeout=30
        )
        if not confirmed:
            return
        
        success, message = self.logic.group_manager.dissolve_group(
            group_data["id"],
            user_id
        )
        
        if not success:
            msg = self.templates.build_error("操作失败", message)
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_group_dissolved(group_data["id"], group_data["name"])
        await self.send_message(event, msg)
    
    async def _handle_exit_group(self, event, user_id, source_group_id):
        group_data = self.logic.group_manager.get_group_by_source(source_group_id)
        
        if not group_data:
            msg = self.templates.build_error("无反馈组", "当前群未加入任何反馈组")
            await self.send_message(event, msg)
            return
        
        # 检查权限：创建者不能退出，只能解散
        creator_id = group_data.get("creator_id")
        if user_id == creator_id:
            msg = self.templates.build_error("权限不足", 
                "创建者不能退出反馈组，只能解散。如需解散，请选择'解散反馈组'")
            await self.send_message(event, msg)
            return
        
        # 确认操作（一条消息，静默退出）
        confirmed = await self._ask_confirm(
            event, self.templates.build_exit_confirm(group_data["name"], group_data["id"]),
            timeout=30
        )
        if not confirmed:
            return
        
        success, message = self.logic.group_manager.remove_group_from_feedback_group(
            group_data["id"],
            source_group_id
        )
        
        if not success:
            msg = self.templates.build_error("操作失败", message)
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_group_exited(group_data["name"], group_data["id"])
        await self.send_message(event, msg)
    
    async def register_global_admin_commands(self):
        
        @command("反馈全局管理", help="全局管理员命令", hidden=True)
        async def global_admin_command(event):
            user_id = event.get_user_id()
            
            # 检查是否为全局管理员
            if not self.logic.is_global_admin(user_id):
                msg = self.templates.build_error("权限不足", 
                    "此命令仅限全局管理员使用")
                await self.send_message(event, msg)
                return
            
            # 全局管理员菜单 + 选择（一条消息含选项，静默退出）
            ga_options = ["列出所有反馈组", "重新设定组管理员", "解散反馈组"]
            choice = await self._ask_choice(
                event, self.templates.build_global_admin_menu(),
                ga_options, 60
            )
            if choice is None:
                return
            
            if choice == 0:
                await self._handle_list_all_groups(event)
            elif choice == 1:
                await self._handle_reset_group_admin(event, user_id)
            elif choice == 2:
                await self._handle_global_dissolve_group(event, user_id)
    
    async def _handle_list_all_groups(self, event):
        all_groups = self.logic.group_manager.list_all_groups()
        
        if not all_groups:
            msg = self.templates.build_error("无反馈组", "当前没有任何反馈组")
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_all_groups_list(all_groups)
        await self.send_message(event, msg)
    
    async def _handle_reset_group_admin(self, event, user_id):
        # 提示输入反馈组ID（静默，超时/空直接退出）
        msg = self.templates.build_input_prompt("请输入要修改的反馈组ID:")
        await self.send_message(event, msg)
        group_id = await self._silent_wait(event, 60)
        if group_id is None or not group_id:
            return
        
        # 反馈组不存在 → 静默退出
        group_data = self.logic.group_manager.get_group(group_id)
        if not group_data:
            return
        
        # 显示当前管理员
        creator_id = group_data.get("creator_id", "")
        current_admins = group_data.get("admin_ids", [])
        msg = self.templates.build_current_admins(group_id, group_data["name"], creator_id, current_admins)
        await self.send_message(event, msg)
        
        # 提示输入新的管理员ID（用逗号分隔）
        msg = self.templates.build_input_prompt(
            "请输入新的管理员ID列表（用逗号分隔，第一个ID将成为创建者）:")
        await self.send_message(event, msg)
        
        # 等待用户输入新的管理员ID
        input_text = await self._silent_wait(event, 60)
        if input_text is None or not input_text:
            return
        
        new_admins = [admin.strip() for admin in input_text.split(",") if admin.strip()]
        
        if not new_admins:
            return

        # 更新管理员列表
        success, message = self.logic.group_manager.update_group_admins(
            group_id,
            new_admins,
            user_id
        )
        
        if not success:
            msg = self.templates.build_error("操作失败", message)
            await self.send_message(event, msg)
            return
        
        msg = self.templates.build_admins_updated(group_id, new_admins)
        await self.send_message(event, msg)
    
    async def _handle_global_dissolve_group(self, event, user_id):
        # 提示输入反馈组ID
        msg = self.templates.build_input_prompt("请输入要解散的反馈组ID:")
        await self.send_message(event, msg)
        
        # 等待用户输入反馈组ID
        group_id = await self._silent_wait(event, 60)
        if group_id is None or not group_id:
            return

        # 检查反馈组是否存在
        group_data = self.logic.group_manager.get_group(group_id)
        if not group_data:
            return
        
        # 确认操作（一条消息，静默退出）
        confirmed = await self._ask_confirm(
            event, self.templates.build_dissolve_confirm(group_data["name"], group_id),
            timeout=30
        )
        if not confirmed:
            return

        success, message = self.logic.group_manager.dissolve_group(
            group_id,
            user_id
        )

        if not success:
            msg = self.templates.build_error("操作失败", message)
            await self.send_message(event, msg)
            return

        msg = self.templates.build_group_dissolved(group_id, group_data["name"])
        await self.send_message(event, msg)
