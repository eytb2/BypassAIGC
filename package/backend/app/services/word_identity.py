"""Word 会话与文档登记的稳定账号身份。

问题：SQLite 的自增主键在删除「最大 id」的行之后会被复用。
实测（SQLite 3.50.4）：users 的 id 为 1、2、3，删除 3 之后新建的账号再次得到 id=3。
如果只按 user_id 判断归属，新账号会继承被删除账号的 Word 文档与修改历史。

做法：会话与文档登记除了记录 user_id，还记录一个「账号身份指纹」owner_key。
它由 user_id、账号创建时间（User.created_at，创建之后代码中没有任何地方改写）与
邮箱计算摘要得到，因此：
- 同一个账号每次算出的值都相同；
- 被删除账号的 id 被新账号复用后，创建时间不同，指纹不同，旧数据不会被认领；
- 只保存摘要，不保存也不返回卡密、访问链接等任何凭据。

旧数据没有指纹（非破坏性兼容）：不迁移、不删除。能否确认是本人的数据，按
「归属 ID 相同、账号创建时间不晚于会话、邮箱没有矛盾」判断；缺少判断所需的信息时
无法确认，保持原有行为。
"""

import hashlib
from datetime import datetime
from typing import Optional

OWNER_KEY_FIELD = "owner_key"


def _iso(value) -> str:
    """把时间统一成 ISO 字符串；None 返回空字符串。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _parse(value) -> Optional[datetime]:
    raw = _iso(value)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def owner_key_of(user) -> Optional[str]:
    """账号身份指纹。账号缺少创建时间时无法生成稳定指纹，返回 None。"""
    created = _parse(getattr(user, "created_at", None))
    if created is None:
        return None
    raw = "|".join(("user", str(getattr(user, "id", None)), created.isoformat(),
                    (getattr(user, "email", None) or "").strip().lower()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def session_owner_key(session: dict) -> Optional[str]:
    return session.get(OWNER_KEY_FIELD) or None


def legacy_confirmed(session: dict, user) -> Optional[bool]:
    """没有指纹的旧数据是否确定属于当前账号。

    返回 True 表示可以确认是本人；False 表示可以确认不是本人（账号创建晚于会话，或邮箱矛盾）；
    None 表示缺少判断所需的信息，无法确认。
    """
    if session.get("user_id") != getattr(user, "id", None):
        return False
    account_created = _parse(getattr(user, "created_at", None))
    session_created = _parse(session.get("created_at"))
    if account_created is None or session_created is None:
        return None
    if account_created > session_created:
        # 会话比这个账号创建得更早：这个 id 曾属于之前被删除的另一个账号。
        return False
    session_email = (session.get("user_email") or "").strip().lower()
    account_email = (getattr(user, "email", None) or "").strip().lower()
    if session_email and account_email and session_email != account_email:
        return False
    if session_email and not account_email:
        return None
    return True


def verify_session_owner(session: dict, user) -> bool:
    """会话是否属于当前账号。所有按会话访问的路径都应经过这里。"""
    expected = owner_key_of(user)
    stored = session_owner_key(session)
    if stored:
        return bool(expected) and stored == expected
    if session.get("user_id") != getattr(user, "id", None):
        return False
    confirmed = legacy_confirmed(session, user)
    # 无法确认时保持原有行为（按归属 ID 兼容），不拒绝访问，也不改动数据。
    return confirmed is not False


def session_owned_by_identity(session: dict, user_id: int, owner_key: Optional[str]) -> bool:
    """在已经拿到账号 id 与指纹的场合（如列表过滤）判断归属，避免逐个加载账号。"""
    stored = session_owner_key(session)
    if stored:
        return owner_key is not None and stored == owner_key
    return session.get("user_id") == user_id


def stamp_session(session: dict, user) -> None:
    """把账号身份指纹写入会话（只写指纹本身，不写任何凭据）。"""
    key = owner_key_of(user)
    if key:
        session[OWNER_KEY_FIELD] = key
