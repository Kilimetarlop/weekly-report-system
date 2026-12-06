# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# Copyright (c) 2026 Kilimetarlop. All rights reserved except as licensed.
"""批示提醒的个人查询密钥（2026-12-06）。

每人可以生成一个密钥（不需要最高权限审批），用在两处：
- 查询链接 /q/<密钥>/：不用登录，微信里点开就能看到有几条批示待反馈和它们的标题；
- 接口 /api/pending：给 OpenClaw 等程序定期查询，返回 JSON，里面带一段可以直接转发的提醒文字。

只给条数、标题、批示人和时间，不给批示正文和反馈说明。密钥明文保存（本人随时能再看到），
重新生成即作废旧的；账号停用后密钥自动失效。
"""
import secrets
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from .models import InstructionMessage, InstructionReceipt, QueryKey
from .services import active, audit

PREFIX = 'wr_'
MAX_LINES = 5  # 提醒文字里最多列几条标题，其余写“等 N 条”


def _new_secret():
    return PREFIX + secrets.token_urlsafe(24)


def key_of(user):
    return QueryKey.objects.filter(user=user).first()


@transaction.atomic
def issue(user):
    """生成或重新生成（旧的立即作废）。"""
    old = QueryKey.objects.select_for_update().filter(user=user).first()
    if old:
        old.secret, old.created_at, old.last_used_at = _new_secret(), timezone.now(), None
        old.save()
        audit(user, None, 'query_key_reset', user)
        return old
    key = QueryKey.objects.create(user=user, secret=_new_secret())
    audit(user, None, 'query_key_create', user)
    return key


@transaction.atomic
def revoke(user):
    if QueryKey.objects.filter(user=user).delete()[0]:
        audit(user, None, 'query_key_revoke', user)


def find(secret):
    """按密钥找到本人；密钥不对、已作废或账号已停用都返回 None。"""
    secret = (secret or '').strip()
    if not secret.startswith(PREFIX) or len(secret) > 64:
        return None
    key = QueryKey.objects.filter(secret=secret).select_related('user', 'user__stop_period').first()
    if key is None or not active(key.user):
        return None
    now = timezone.now()
    if key.last_used_at is None or now - key.last_used_at > timedelta(minutes=1):
        QueryKey.objects.filter(pk=key.pk).update(last_used_at=now)
    return key.user


def parse_since(value):
    """since：上次查询返回的 checked_at。没有时区的按北京时间；地址里没编码的“+08:00”会变成空格，这里补回来。"""
    value = (value or '').strip()
    if not value:
        return None
    try:
        moment = parse_datetime(value) or parse_datetime(value.replace(' ', '+'))
    except ValueError:
        moment = None
    if moment is None:
        raise ValueError('since 格式不对，请原样传回上次结果里的 checked_at，例如 2026-12-06T13:00:00+08:00')
    return timezone.make_aware(moment) if timezone.is_naive(moment) else moment


def _local(moment):
    return timezone.localtime(moment).isoformat(timespec='seconds') if moment else None


def _short(moment):
    return timezone.localtime(moment).strftime('%m-%d %H:%M')


def pending_items(user):
    """待反馈的批示：收件记录还没回答（read_at 为空），批示没撤回。原批示人在对话里接着写过的算“继续批示”，时间取最后一次。"""
    receipts = list(InstructionReceipt.objects.filter(user=user, read_at__isnull=True, instruction__withdrawn_at__isnull=True)
                    .select_related('instruction', 'instruction__author'))
    follow = {}
    for message in InstructionMessage.objects.filter(receipt__in=receipts).exclude(author_id=user.pk).order_by('created_at', 'pk'):
        follow[message.receipt_id] = message.created_at
    items = []
    for receipt in receipts:
        instruction = receipt.instruction
        at = follow.get(receipt.pk, instruction.created_at)
        items.append({'id': instruction.pk, 'type': '继续批示' if receipt.pk in follow else '批示', 'from': instruction.author.name,
                      'about': instruction.subject, 'at': at})
    return sorted(items, key=lambda item: item['at'], reverse=True)


def feedback_items(user):
    """最高权限：自己写的批示收到、还没看过的反馈（只给谁、什么状态、哪条批示，不给说明文字）。"""
    receipts = InstructionReceipt.objects.filter(instruction__author=user, seen_by_author=False, instruction__withdrawn_at__isnull=True).select_related('instruction', 'user')
    items = [{'id': r.instruction_id, 'from': r.user.name, 'status': r.get_status_display() or '已回复', 'about': r.instruction.subject,
              'at': r.responded_at or r.instruction.created_at} for r in receipts]
    return sorted(items, key=lambda item: item['at'], reverse=True)


def _lines(items, text):
    lines = [text(item) for item in items[:MAX_LINES]]
    if len(items) > MAX_LINES:
        lines.append(f'…… 等共 {len(items)} 条')
    return lines


def _base(base_url):
    return (base_url or settings.PUBLIC_BASE_URL).rstrip('/')


def handle_url(base_url=None):
    """去处理的入口：/my/ 是成员和组长看批示的页面，最高权限打开会自动转到首页（新反馈在那里）。"""
    return _base(base_url) + '/my/'


def message_for(user, pending, feedback, base_url=None):
    """可以原样转发到微信的提醒文字；没有需要处理的事时为“暂无……”。"""
    url = handle_url(base_url)
    parts = []
    if pending:
        parts.append(f'你有 {len(pending)} 条批示待反馈：')
        parts += _lines(pending, lambda i: f'· {i["about"]}（{i["from"]}{"继续批示" if i["type"] == "继续批示" else ""}，{_short(i["at"])}）')
    if feedback:
        parts.append(f'你写的批示有 {len(feedback)} 条新反馈：')
        parts += _lines(feedback, lambda i: f'· {i["from"]}：{i["status"]} — {i["about"]}')
    if not parts:
        return f'【周报平台】{user.name}：暂无待反馈的批示。'
    return '\n'.join([f'【周报平台】{user.name}'] + parts + [f'去处理（需登录）：{url}'])


def status(user, since=None, now=None, base_url=None):
    """查询结果（JSON 可直接序列化）。

    new：since 之后出现的条数（新批示、新的继续批示、新反馈）；notify：是否值得提醒——
    给了 since 时只在有新的时为 true，没给 since 时只要有待处理的就为 true。
    """
    now = now or timezone.now()
    pending = pending_items(user)
    feedback = feedback_items(user) if user.is_staff else []
    everything = pending + feedback
    new = [item for item in everything if since is None or item['at'] > since]
    data = {
        # checked_at 保留到微秒：下次作为 since 传回时，同一秒里早先出现的不会被当成新的再提醒一次
        'account': user.account, 'name': user.name, 'checked_at': timezone.localtime(now).isoformat(),
        'pending': len(pending), 'items': [{**i, 'at': _local(i['at']), 'new': since is None or i['at'] > since} for i in pending],
    }
    if user.is_staff:
        data['feedback'] = len(feedback)
        data['feedback_items'] = [{**i, 'at': _local(i['at']), 'new': since is None or i['at'] > since} for i in feedback]
    data.update({'new': len(new), 'notify': bool(new), 'message': message_for(user, pending, feedback, base_url), 'url': handle_url(base_url)})
    return data


def skill_text(user, secret, base_url=None):
    """给 OpenClaw 用的 SKILL.md（已填好本人的密钥）。"""
    return SKILL_TEMPLATE.replace('{BASE}', _base(base_url)).replace('{KEY}', secret).replace('{NAME}', user.name)


SKILL_TEMPLATE = """---
name: weekly-report-pending
description: 查询周报平台上 {NAME} 有没有待反馈的批示（最高权限账号查的是批示的新反馈），有新的就提醒用户。用于定时检查，或用户问“有没有新批示”时。
---

# 周报平台批示提醒

## 什么时候用

- 定时检查（心跳或定时任务，建议每 30 分钟一次；夜里 23:00–7:00 可以不查）。
- 用户问“周报有没有新批示 / 有没有要反馈的”时，立即查一次。

## 怎么查

运行（密钥是用户本人的：不要在回复里显示，不要发给别人）：

```bash
curl -s -G "{BASE}/api/pending" \\
  -H "Authorization: Bearer {KEY}" \\
  --data-urlencode "since=<上次结果里的 checked_at；第一次不传这一行>"
```

不能运行命令、只能打开网址时，用：`{BASE}/api/pending?key={KEY}`（效果相同，但网址会留在日志里，能用上面的就用上面的）。

返回 JSON，主要看这几项：

| 字段 | 含义 |
| --- | --- |
| `checked_at` | 这次查询的时间。记下来，下次放进 `since`，就只提醒新出现的 |
| `pending` / `items` | 待反馈的批示条数和列表（标题 `about`、批示人 `from`、时间 `at`、是否新出现 `new`） |
| `feedback` / `feedback_items` | 只有最高权限账号有：自己写的批示收到的新反馈 |
| `notify` | 是否需要提醒：传了 since 时只在有新的时为 true；没传时只要有待处理的就为 true |
| `message` | 已经写好的提醒文字，可以原样发给用户 |

## 怎么处理结果

1. `notify` 为 true：把 `message` 原样发给用户（例如发到微信）。为 false：不打扰用户。
2. 把 `checked_at` 存到记忆里（例如 `memory/weekly-report-pending.json`），下次查询作为 `since`。
3. 想每天早上汇总一次没处理完的：那次查询不传 `since`。
4. 返回 `{"error": "查询密钥无效或已作废……"}`（HTTP 401）：密钥已失效（重新生成过、关闭了或账号停用），告诉用户登录周报平台，在左下角“批示提醒”里重新生成，然后停止定时查询。
5. 返回 `{"error": "查询太频繁……"}` 或“失败次数过多”（HTTP 429）：这次跳过，下一个周期再查。
6. 查询结果里没有批示正文；要看内容、回答批示，请用户登录 {BASE}/my/ 。不要替用户回答批示。
"""
