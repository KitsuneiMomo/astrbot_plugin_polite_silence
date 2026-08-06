import re
import time
import random
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star
from astrbot.api.provider import ProviderRequest, LLMResponse
from astrbot.api import AstrBotConfig, logger
from astrbot.api.platform import MessageType


PRIVATE_MESSAGE_TYPES = {MessageType.FRIEND_MESSAGE}


def resolve_trigger_percent(config: dict, is_private: bool) -> int:
    """按消息类型解析触发概率。

    群聊始终使用全局 `trigger_percent`；私聊在 `trigger_percent_private`
    未配置或为 -1 时跟随全局概率，配置为 0..100 时使用私聊独立概率。
    """
    def _clamp(value, default):
        try:
            return max(0, min(100, int(value)))
        except (TypeError, ValueError):
            return default

    if is_private:
        private_percent = config.get("trigger_percent_private", -1)
        if private_percent not in (None, "", -1):
            return _clamp(private_percent, 30)
    return _clamp(config.get("trigger_percent", 30), 30)

class AIBanPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig = None):
        super().__init__(context)
        self.config = config or {}
        # 用于保存拒答名单。格式为 { "用户ID:群号(或global)": {"expire": 解封时间戳, "name": "昵称", "index": 序号} }
        self.ignored_users = {}
        self.next_index = 1
        self.ban_tag_pattern = re.compile(r'<ignore(?:\s+([^>]*))?>(.*?)</ignore>|<ignore(?:\s+([^>]*))?\s*/>', re.DOTALL)

    def check_whitelist(self, user_id: str) -> bool:
        """检查用户是否在配置的白名单中"""
        whitelist_str = self.config.get("whitelist_users", "")
        whitelist = [x.strip() for x in whitelist_str.split(",") if x.strip()]
        return str(user_id) in whitelist

    def rebuild_indexes(self):
        """清理过期数据，并重新从 1 开始对剩余有效记录连续编号"""
        now = time.time()
        valid_users = {}
        idx = 1
        # 按照原来的插入顺序重新整理，避免直接遍历修改字典大小时报错
        for key, info in self.ignored_users.items():
            if now < info.get("expire", 0):
                info["index"] = idx
                valid_users[key] = info
                idx += 1
        self.ignored_users = valid_users
        self.next_index = idx

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def intercept_banned_users(self, event: AstrMessageEvent):
        """全局消息过滤器：如果发送者在拒答名单内，则阻止其进入 LLM 决策"""
        sender_id = str(event.get_sender_id())
        
        # 白名单直接放行
        if self.check_whitelist(sender_id):
            return
            
        sender_name = event.get_sender_name() or sender_id
        group_id = event.get_group_id()
        current_scope = str(group_id) if group_id else "private"
        
        # 检查用户是否在拒答名单中 (同时检查全局拒答 和 当前群/私聊的拒答)
        keys_to_check = [f"{sender_id}:global", f"{sender_id}:{current_scope}"]
        
        for key in keys_to_check:
            if key in self.ignored_users:
                user_info = self.ignored_users[key]
                expire_time = user_info.get("expire", 0)
                if time.time() < expire_time:
                    # 依然在拒答期内，拦截消息传播
                    rem_mins = int((expire_time - time.time()) / 60)
                    logger.info(f"已忽略来自用户 {sender_name}({sender_id}) 的消息，距离恢复回应还剩: {rem_mins} 分钟。")
                    event.stop_event()
                    return
                else:
                    # 拒答已过期，自动恢复对话（由于不影响序号连贯性的使用，此处暂不进行全局重构，留到管理员操作时整理，以节省性能消耗）
                    del self.ignored_users[key]
                    logger.info(f"与用户 {sender_name}({sender_id}) 的拒答状态已到期，自动恢复对话。")

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req: ProviderRequest):
        sender_id = str(event.get_sender_id())
        
        # 白名单直接放行
        if self.check_whitelist(sender_id):
            return
            
        sender_name = event.get_sender_name() or sender_id
        
        # 2. 依据概率触发，注入系统提示词让 AI 具备选择离开对话的能力
        trigger_percent = resolve_trigger_percent(
            self.config,
            self._is_private_event(event),
        )
        
        if random.randint(1, 100) <= trigger_percent:
            ignore_prompt = self.config.get("ignore_prompt", "")
            if ignore_prompt:
                context_hint = f"\n(系统级通知：当前正与你对话的用户昵称为 {sender_name}，ID为 {sender_id}，若选择拒答请使用格式：<ignore id=\"{sender_id}\" duration=\"分钟数\" />)"
                if req.system_prompt:
                    req.system_prompt += f"\n{ignore_prompt}{context_hint}"
                else:
                    req.system_prompt = f"{ignore_prompt}{context_hint}"

    @staticmethod
    def _is_private_event(event: AstrMessageEvent) -> bool:
        """判断当前消息是否为私聊；获取消息类型失败时按非私聊处理。"""
        getter = getattr(event, "get_message_type", None)
        if not callable(getter):
            return False
        try:
            return getter() in PRIVATE_MESSAGE_TYPES
        except Exception:
            return False

    @filter.on_llm_response()
    async def on_llm_response(self, event: AstrMessageEvent, response: LLMResponse):
        if not response or not response.completion_text:
            return
            
        # 3. 检查 AI 回复中是否包含拒答 XML 指令 <ignore ...>
        matches = list(self.ban_tag_pattern.finditer(response.completion_text))
        
        ignored_someone = False
        for match in matches:
            # 判断是自闭合标签还是双标签
            if match.group(3) is not None:
                attr_str = match.group(3)
                inner_text = ""
            else:
                attr_str = match.group(1) or ""
                inner_text = (match.group(2) or "").strip()
                
            attrs = {}
            if attr_str:
                for attr_match in re.finditer(r'(\w+)=["\']([^"\']*)["\']', attr_str):
                    attrs[attr_match.group(1).lower()] = attr_match.group(2).strip()
            
            # 提取目标 ID 与持续时间
            target_id = attrs.get("id") or attrs.get("user") or attrs.get("user_id") or attrs.get("target")
            duration_str = attrs.get("duration") or attrs.get("time") or attrs.get("minutes")
            
            if not target_id:
                if inner_text and not inner_text.isdigit():
                    target_id = inner_text
                elif inner_text and inner_text.isdigit() and duration_str:
                    target_id = inner_text
            
            if not duration_str:
                if inner_text and inner_text.isdigit():
                    duration_str = inner_text
            
            if target_id and not duration_str and inner_text.isdigit():
                duration_str = inner_text
                
            if not target_id and not duration_str and ":" in inner_text:
                parts = inner_text.split(":")
                if len(parts) == 2:
                    target_id = parts[0].strip()
                    duration_str = parts[1].strip()
            
            if not target_id or not duration_str or not duration_str.isdigit():
                continue
                
            target_id = target_id.strip()
            
            # 保护白名单用户
            if self.check_whitelist(target_id):
                continue
                
            ignore_minutes = int(duration_str)
            
            # 安全越界收拢
            min_time = self.config.get("min_ignore_minutes", 10)
            max_time = self.config.get("max_ignore_minutes", 1440)
            actual_ignore_minutes = max(min_time, min(ignore_minutes, max_time))
            
            # 判断拒答范围：全局还是单群
            is_global = self.config.get("is_global_ignore", False)
            group_id = event.get_group_id()
            scope_id = "global" if is_global else (str(group_id) if group_id else "private")
            
            # 获取名字（大部分情况下发起人即为被拒答人）
            current_sender = str(event.get_sender_id())
            target_name = event.get_sender_name() if target_id == current_sender else target_id

            ban_key = f"{target_id}:{scope_id}"
            
            # 写入临时记录（序号设为临时 0，稍后统一重构）
            self.ignored_users[ban_key] = {
                "expire": time.time() + (actual_ignore_minutes * 60),
                "name": target_name,
                "index": 0
            }
            ignored_someone = True
            
            scope_name = "所有群聊(全局)" if is_global else "当前所在群聊/私聊"
            logger.info(f"🛡️ AI 选择离开对话！对用户 {target_name}({target_id}) 在 {scope_name} 的消息停止回应 {actual_ignore_minutes} 分钟。")

        # 将匹配的所有的 XML 标签都从文本中剔除
        if matches:
            response.completion_text = self.ban_tag_pattern.sub("", response.completion_text).strip()
            if not response.completion_text and ignored_someone:
                response.completion_text = "（机器人已离开当前对话）"
            elif not response.completion_text:
                response.completion_text = "（无效的指令或目标在白名单中）"
                
            # 若发生了拉黑，立刻执行一次索引整理，确保序号完美连续
            if ignored_someone:
                self.rebuild_indexes()

    # --- 管理员手动操作指令 ---
    
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("unignore")
    async def unignore_user(self, event: AstrMessageEvent, target: str = ""):
        '''手动恢复与某用户的对话，用法：/unignore 用户号 或 /unignore 序号'''
        target = target.strip().strip("[]") # 兼容用户复制带方括号的序号
        if not target:
            yield event.plain_result("❌ 请提供目标用户ID或序号，例如：/unignore 12345 或 /unignore 1")
            return
            
        # 操作前先整理一次索引，确保当前在用序号百分百准确
        self.rebuild_indexes()
            
        # 寻找包含该 target 的所有拒答记录（通过ID或序号）
        keys_to_delete = []
        for k, v in self.ignored_users.items():
            t_id, scope = k.split(":", 1)
            if target == t_id or target == str(v.get("index", "")):
                keys_to_delete.append(k)
        
        if keys_to_delete:
            for k in keys_to_delete:
                del self.ignored_users[k]
            # 删除后立刻重新排版，使剩余的序号不留空缺、连续递补
            self.rebuild_indexes()
            yield event.plain_result(f"✅ 已成功恢复与目标 {target} 的所有对话连接。")
        else:
            yield event.plain_result(f"⚠️ 目标 {target} 当前不在拒绝回应名单中。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("ignorelist")
    async def show_ignorelist(self, event: AstrMessageEvent):
        '''查看被 AI 拒绝回应的用户列表'''
        # 查看前强制整理并剔除过期用户，重组干净的序号 1..N
        self.rebuild_indexes()
        
        now = time.time()
        msg_lines = ["🛡️ 当前被 AI 拒绝回应的成员名单："]
        
        if not self.ignored_users:
            yield event.plain_result("🍵 列表为空，目前AI正在正常回应所有人。")
            return
            
        for key, user_info in self.ignored_users.items():
            target_id, scope = key.split(":", 1)
            exp_time = user_info.get("expire", 0)
            target_name = user_info.get("name", target_id)
            idx = user_info.get("index", "?")
            
            rem_mins = int((exp_time - now) / 60)
            
            # 友好展示范围文字
            if scope == "global":
                scope_text = "全局"
            elif scope == "private":
                scope_text = "私聊"
            else:
                scope_text = f"群 {scope}"
                
            msg_lines.append(f"[{idx}] 👤 {target_name} ({target_id}) | 范围: {scope_text} | 剩余: {rem_mins} 分钟")
            
        yield event.plain_result("\n".join(msg_lines))
