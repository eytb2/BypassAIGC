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
无法确认时不向普通账号开放，文件原样保留。
"""

import hashlib
from datetime import datetime, timezone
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
        value = datetime.fromisoformat(raw)
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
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
    # 部分旧版把管理员列表中的显示文字写回了邮箱字段。
    if session_email == "管理员自建" and user.is_admin and not account_email:
        return True
    if session_email and account_email and session_email != account_email:
        return False
    if session_email and not account_email:
        return None
    return True


def verify_session_owner(session: dict, user) -> bool:
    """会话是否属于当前账号。所有按会话访问的路径都应经过这里。"""
    if session.get("user_id") != user.id:
        return False
    stored = session_owner_key(session)
    if stored:
        return stored == owner_key_of(user)
    return legacy_confirmed(session, user) is True


def current_owner_key(user_id: int, session=None) -> Optional[str]:
    """从当前数据库验证文件所有者。缺少身份信息时保留文件但不授予访问权。"""
    from app.database import SessionLocal
    from app.models.models import User
    if not user_id:
        return None
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if not user or (session is not None and not verify_session_owner(session, user)):
            return None
        return owner_key_of(user)


def session_owned_by_identity(session: dict, user_id: int, owner_key: Optional[str]) -> bool:
    if not owner_key or session.get("user_id") != user_id:
        return False
    return (session_owner_key(session) or current_owner_key(user_id, session)) == owner_key
