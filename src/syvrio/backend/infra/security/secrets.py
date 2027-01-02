"""会话存储和记忆校验共用的凭据识别逻辑。"""

import re

# 明确赋值保留 Unicode 值；仅靠空白分隔时要求 ASCII 凭据形态，避免把中文描述当密码。
SECRET_RE = re.compile(
    r"(api[_ -]?key|access[_ -]?token|secret|password|passwd|密码|口令|验证码|私钥)"
    r"(?:\s*(?:是|为|[:：=])\s*\S{4,}|[!-~]{4,}|\s+[!-~]{4,})"
    r"|((?:api\s*)?(?:密钥|秘钥)|(?:访问)?令牌|凭据)"
    r"(?:\s*[:：=]\s*[\"'“‘]?[A-Za-z0-9_./+~-]{4,}"
    r"|\s*(?:是|为)?\s*[\"'“‘]?(?=[A-Za-z0-9_./+~-]*[0-9_./+~-])[A-Za-z0-9_./+~-]{4,})",
    re.I,
)


REDACTED_PLACEHOLDER = "[敏感信息已隐藏]"


def contains_secret(text: str) -> bool:
    """脱敏占位符本身不算凭据，按占位符分片匹配避免前后文拼接误报。"""
    return any(SECRET_RE.search(part) for part in text.split(REDACTED_PLACEHOLDER))


def redact_secrets(text: str) -> str:
    """会话落盘前隐藏已识别凭据，按占位符分片替换保留占位符之后的正常文本。"""
    return REDACTED_PLACEHOLDER.join(
        SECRET_RE.sub(REDACTED_PLACEHOLDER, part) for part in text.split(REDACTED_PLACEHOLDER)
    )
