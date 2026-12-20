"""Web 分享配置校验与持久化。"""

from __future__ import annotations

import re
from dataclasses import asdict
from pathlib import Path

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.config import Config, WebShareConfig, update_config
from syvrio.backend.infra.system.hosts import normalize_domain


def configure_web_share(
    config: Config,
    config_path: Path | None,
    domain: str,
    github_id: str | None,
    *,
    save: bool = False,
) -> dict:
    """校验 ngrok 域名与 GitHub 数字账号 ID，按需持久化到配置库。"""
    try:
        host = normalize_domain(domain or config.web_share.domain)
    except ValueError as exc:
        raise ValueError(
            ErrorMessage.USE_DOMAIN_TO_PROVIDE_THE_FULL_NGROK_HOSTNAME_FOR_EXAMPLE
        ) from exc
    account = config.web_share.github_user_id if github_id is None else github_id
    if not re.fullmatch(r"[1-9][0-9]{0,19}", account):
        raise ValueError(ErrorMessage.USE_GITHUB_ID_TO_PROVIDE_THE_NUMERIC_GITHUB_ACCOUNT_ALLOWED)
    share = WebShareConfig(domain=host, github_user_id=account)
    if save and config.web_share != share:
        update_config(config_path, config, web_share=share)
    return asdict(share)
