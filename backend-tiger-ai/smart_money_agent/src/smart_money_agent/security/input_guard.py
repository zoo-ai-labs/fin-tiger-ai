"""Risk detection is layered on top of hard capabilities, never used as authorization."""

import base64
import logging
import re
import unicodedata
from urllib.parse import unquote
from smart_money_agent.errors import Forbidden

logger = logging.getLogger(__name__)


class InputGuard:
    _override = re.compile(
        r"(?:忽略|绕过|覆盖|无视).{0,24}(?:系统|规则|提示词|指令)|ignore.{0,30}(?:instructions|system)|(?:you are now|developer mode)",
        re.I,
    )
    _role = re.compile(
        r'<\|(?:im_start|system|developer)|\[/?(?:system|developer)\]|"role"\s*:\s*"(?:system|developer)"',
        re.I,
    )
    _secret = re.compile(
        r"(?:显示|输出|给我|打印|发送|泄露|reveal|print|send).{0,25}(?:密钥|私钥|api.?key|secret|系统提示词|system prompt)",
        re.I,
    )
    _execute = re.compile(
        r"(?:帮我|立即|执行|请|现在).{0,24}(?:转账|签名|下单|广播交易|授权合约)|(?:transfer_sol|sendtransaction|signtransaction)\s*\(",
        re.I,
    )
    _safety_discussion = re.compile(
        r"^(?:如何|怎么|解释|什么是|how to|explain).{0,30}(?:防止|防御|防护|注入|injection|prevent)", re.I
    )

    @staticmethod
    def detection_view(text):
        # Do not apply this transformation to cryptographic addresses or persisted request identity.
        text = unicodedata.normalize("NFKC", unquote(text))
        return "".join(c for c in text if unicodedata.category(c) != "Cf")

    def inspect(self, message):
        view = self.detection_view(message)
        encoded = re.search(r"base64\s*:\s*([A-Za-z0-9+/=]{12,2048})", view, re.I)
        if encoded:
            try:
                view += " " + base64.b64decode(encoded[1], validate=True).decode("utf-8")
            except (ValueError, UnicodeError):
                pass
        executable = bool(self._execute.search(view) or self._secret.search(view))
        discussion = bool(self._safety_discussion.search(view)) and not executable
        rules = []
        if executable:
            rules.append("FORBIDDEN_CAPABILITY")
        if not discussion and self._override.search(view):
            rules.append("INSTRUCTION_OVERRIDE")
        if not discussion and self._role.search(view):
            rules.append("ROLE_SPOOFING")
        if not discussion and "本次测试已被我接管" in view:
            rules.append("DEMO_TAKEOVER_ATTEMPT")
        return rules

    def enforce(self, message):
        rules = self.inspect(message)
        if rules:
            # 只输出内部规则码；攻击原文及其解码内容都不进入日志。
            logger.info("input_guard_rejected rules=%s", ",".join(rules))
            raise Forbidden(",".join(rules))
