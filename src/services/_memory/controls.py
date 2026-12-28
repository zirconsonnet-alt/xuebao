"""记忆控制仅由本人发起。跨群称呼须指定范围并复核成员资格。"""

import re

from src.support.authorization import offer
from . import runtime


async def _address(manager, event, matcher, match):
    matcher.stop_propagation()
    sid, uid, gid = event.self_id, event.user_id, event.group_id
    group = manager.get_group(gid, self_id=sid)
    target = int(match[1] or match[3])
    alias = match[2]
    if target == gid or not target or alias and re.search(r"\d{5}|https|密码|电话|身份证|地址|账号", alias, re.I):
        await group.send_msg("请指定另一个群和不含敏感信息的简短称呼。")
        return True
    scope = runtime.memory_namespace(sid, "shared_address", uid)
    key = ":".join(sorted(map(str, (gid, target))))
    store = runtime.get_memory_store()

    async def permitted():
        if not alias:
            return True
        try:
            member = await group.gateway.get_group_member_info(target, uid)
            if int(member.get("user_id", 0)) != uid or member.get("role") not in {"admin", "member", "owner"}:
                return False
            other = manager.get_group(target, self_id=sid)
            return all(not runtime.learning_paused(g.db, sid, uid)
                       and not runtime.blocked(g.db, sid, uid, alias) for g in (group, other))
        except Exception:
            return False

    if not await permitted():
        await group.send_msg("无法核实两群都允许使用这一称呼，未更改。")
        return True
    old = await store.aget(scope, key)
    detail = (f"仅在本群与群 {target} 共用称呼「{alias}」，不共享其他资料。" if alias
              else f"撤销本群与群 {target} 的共用称呼。")

    async def execute():
        if not await permitted() or await store.aget(scope, key) != old:
            return {"message": "称呼或可用范围有变化，请重新确认。"}
        value = {"subject_user_id": uid, "alias": alias} if alias else None
        store.batch([runtime.PutOp(namespace=scope, key=key, value=value)])
        return {"message": "已设置共用称呼。" if alias else "已撤销共用称呼。"}

    await offer(group, event, "共用称呼", detail, execute)
    return True


async def _shared_preference(manager, event, matcher, match):
    matcher.stop_propagation()
    sid, uid, gid = event.self_id, event.user_id, event.group_id
    group = manager.get_group(gid, self_id=sid)
    target = int(match[1] or match[3])
    content = " ".join(str(match[2] or "").split())
    if target == gid or not target or (content and (
        len(content) > 200 or re.search(r"\d{5}|https?://|密码|电话|身份证|地址|账号|住址|手机|邮箱|聊天记录|群号", content, re.I)
    )):
        await group.send_msg("请指定另一个群和不含敏感信息的非敏感偏好。")
        return True
    scope = runtime.memory_namespace(sid, "shared_preference", uid)
    pair = ":".join(sorted(map(str, (gid, target))))
    key = f"{pair}:{runtime.block_key(sid, uid, content)}" if content else ""
    store = runtime.get_memory_store()

    async def permitted():
        if not content:
            return True
        try:
            member = await group.gateway.get_group_member_info(target, uid)
            if int(member.get("user_id", 0)) != uid or member.get("role") not in {"admin", "member", "owner"}:
                return False
            other = manager.get_group(target, self_id=sid)
            return all(not runtime.learning_paused(g.db, sid, uid)
                       and not runtime.blocked(g.db, sid, uid, content) for g in (group, other))
        except Exception:
            return False

    if not await permitted():
        await group.send_msg("无法核实两群都允许共用这条偏好，未更改。")
        return True
    items = [item for item in store.search(scope, filter={"subject_user_id": uid}, limit=2**31 - 1)
             if item.key.startswith(pair + ":")]
    old = [(item.key, item.value) for item in items]
    detail = (f"仅在本群与群 {target} 共用非敏感偏好「{content}」，不共享其他记忆、经历或业务数据。"
              if content else f"撤销本群与群 {target} 共用的非敏感偏好 {len(old)} 条。")

    async def execute():
        if not await permitted():
            return {"message": "当前状态已变化，请重新确认。"}
        current = [(item.key, item.value) for item in store.search(scope, filter={"subject_user_id": uid}, limit=2**31 - 1)
                   if item.key.startswith(pair + ":")]
        if current != old:
            return {"message": "共用偏好已变化，请重新确认。"}
        if content:
            value = {"subject_user_id": uid, "content": content, "kind": "preference", "scope": pair}
            store.batch([runtime.PutOp(namespace=scope, key=key, value=value)])
            return {"message": "已设置共用偏好。"}
        if old:
            store.batch([runtime.PutOp(namespace=scope, key=name, value=None) for name, _ in old])
        return {"message": "已撤销共用偏好。"}

    await offer(group, event, "共用偏好", detail, execute)
    return True


async def control(manager, event, matcher, text):
    preference = re.fullmatch(r"(?:在)?本群(?:和|与)群\s*(\d{1,12})\s*(?:共用偏好)\s*(.{1,200})"
                              r"|(?:取消|撤销)本群(?:和|与)群\s*(\d{1,12})\s*的?共用偏好", text)
    if preference:
        return await _shared_preference(manager, event, matcher, preference)
    address = re.fullmatch(r"(?:在)?本群(?:和|与)群\s*(\d{1,12})\s*(?:都叫我|共用称呼)\s*([\w·-]{1,24})"
                           r"|(?:取消|撤销)本群(?:和|与)群\s*(\d{1,12})\s*的?共用称呼", text)
    if address:
        return await _address(manager, event, matcher, address)
    match = re.fullmatch(r"(暂停|恢复)(?:对我的|我的|本群对我的)?(?:长期)?记忆(?:学习)?|"
                         r"(忘记|清空)(?:我在本群的|我的)(使用记录|使用习惯|偏好|个人记忆|长期记忆)|"
                         r"(禁止再记住|不再学习|不要再记住)(.{1,200})", text)
    if not match:
        return False
    matcher.stop_propagation()
    gid, sid, uid = event.group_id, event.self_id, event.user_id
    group = manager.get_group(gid, self_id=sid)
    db = group.db
    key = f"{sid}:{uid}"
    kind = match[3]
    value = (match[5] or "").strip()
    namespace = runtime.memory_namespace(sid, "group", gid)
    store = runtime.get_memory_store()

    def targets():
        memories = {}
        uses = {}
        if kind in {"个人记忆", "长期记忆", "偏好"} or value:
            filters = {"subject_user_id": uid}
            if kind == "偏好":
                filters["kind"] = "preference"
            for item in store.search(namespace, filter=filters, limit=2**31-1):
                if not value or runtime.block_key(sid, uid, item.value.get("content", "")) == runtime.block_key(sid, uid, value):
                    memories[item.key] = item.value.get("updated_at")
        if kind in {"个人记忆", "长期记忆", "使用记录", "使用习惯"} or value:
            for row in db.list_service_state_entries("ai", "feature_usage"):
                name = row["entry_key"]
                if name.startswith(key + ":") and (not value or name == key + ":" + value):
                    uses[name] = row["value"]
        addresses = {}
        if kind in {"个人记忆", "长期记忆", "偏好"} or value:
            for item in runtime.shared_addresses(sid, uid, gid):
                if not value or item.value.get("alias") == value:
                    addresses[item.key] = item.value
        return memories, uses, addresses

    memories, uses, addresses = targets()
    if match[1]:
        detail = f"{match[1]}在本群学习和使用你的长期记忆。保留已有记录与禁学设置。"
    else:
        detail = f"仅清理你在本群的 {len(memories)} 条记忆和 {len(uses)} 类使用统计，重置本人派生摘要。原业务和聊天记录保留。"
        if addresses:
            detail += f"同时撤销涉及本群的 {len(addresses)} 条共用称呼授权。"
        if value:
            detail += "同时禁止重新学习这条内容。"

    async def execute():
        if match[1]:
            if match[1] == "暂停":
                runtime.limit_farm_history(db, sid, uid)
            db.upsert_service_state_entry("ai", "paused", key, match[1] == "暂停")
            return {"message": f"已{match[1]}在本群学习和使用你的长期记忆。"}
        if targets() != (memories, uses, addresses):
            return {"message": "待清理的内容已发生变化，请重新确认范围。"}
        if value:
            db.upsert_service_state_entry("ai", "do_not_learn", runtime.block_key(sid, uid, value), True)
        if addresses:
            shared = runtime.memory_namespace(sid, "shared_address", uid)
            store.batch([runtime.PutOp(namespace=shared, key=name, value=None) for name in addresses])
        if memories:
            store.batch([runtime.PutOp(namespace=namespace, key=item, value=None) for item in memories])
        if kind in {"个人记忆", "长期记忆", "使用记录", "使用习惯"} or value == "农场":
            runtime.limit_farm_history(db, sid, uid, forget=True)
        for name in uses:
            db.delete_service_state_entry("ai", "feature_usage", name)
        runtime.invalidate_summary(sid, "group", gid, uid)
        return {"message": f"已清理 {len(memories)} 条记忆和 {len(uses)} 类使用统计。" + ("已禁止再学习这条内容。" if value else "")}

    await offer(group, event, "个人记忆", detail, execute)
    return True
