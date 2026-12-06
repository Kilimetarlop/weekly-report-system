# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# Copyright (c) 2026 Kilimetarlop. All rights reserved except as licensed.
"""2026-12-06 批示提醒：个人查询链接 /q/<密钥>/ 和给 OpenClaw 等程序用的 /api/pending。全部为虚构数据。"""
from datetime import date, timedelta
from unittest import mock
from django.test import Client, TransactionTestCase, override_settings
from reports import planning, querykey, security
from reports.models import Audit, Group, GroupMembership as M, Instruction, InstructionReceipt, QueryKey, User
from reports.services import ensure_obligations, period_for
from .test_domain import instant
from .test_security import clear_throttle

PASSWORD = 'Test-only-Password-892!'
EARLY = date(2026, 10, 3)
TEXT = '本月完成数据采集，周五前把进度发到群里'


@override_settings(PUBLIC_BASE_URL='https://weekly.example.invalid')
class QueryApiTests(TransactionTestCase):
    def setUp(self):
        clear_throttle()  # 限流计数表不会被测试框架清空
        self.addCleanup(clear_throttle)

        def make(key, name, order, **extra):
            return User.objects.create_user(f'{key}@example.invalid', PASSWORD, name=name, sort_order=order, created_at=instant(15), **extra)
        self.root = make('root', '虚构最高权限', 0, is_staff=True)
        self.a = make('a', '虚构甲', 1)
        self.b = make('b', '虚构乙', 2)
        self.A = Group.objects.create(name='A组', sort_order=1)
        M.objects.create(user=self.a, group=self.A, role=M.MEMBER, start=EARLY)
        M.objects.create(user=self.b, group=self.A, role=M.MEMBER, start=EARLY)
        ensure_obligations(period_for())
        self.instruction = planning.create_instruction(self.root, Instruction.GROUP, TEXT, group=self.A)

    def api(self, secret, **params):
        return Client().get('/api/pending', params, HTTP_AUTHORIZATION=f'Bearer {secret}')

    def receipt(self, user):
        return InstructionReceipt.objects.get(instruction=self.instruction, user=user)

    def test_member_generates_link_and_sees_counts_and_titles_only(self):
        client = Client()
        client.force_login(self.a)
        page = client.get('/my/alerts/')
        self.assertContains(page, '生成我的查询链接')
        self.assertContains(client.get('/'), 'href="/my/alerts/"')  # 侧栏入口
        client.post('/my/alerts/', {'action': 'issue'})
        secret = QueryKey.objects.get(user=self.a).secret
        self.assertTrue(secret.startswith('wr_'))
        self.assertContains(client.get('/my/alerts/'), f'/q/{secret}/')
        self.assertTrue(Audit.objects.filter(action='query_key_create', operator=self.a).exists())

        public = Client().get(f'/q/{secret}/')  # 不登录
        self.assertContains(public, '小组：A组')
        self.assertContains(public, '1 条')
        self.assertNotContains(public, TEXT)
        self.assertEqual(public['X-Robots-Tag'], 'noindex, nofollow')

        response = self.api(secret)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        data = response.json()
        self.assertEqual((data['pending'], data['notify'], data['new']), (1, True, 1))
        self.assertEqual({k: data['items'][0][k] for k in ('id', 'type', 'from', 'about')},
                         {'id': self.instruction.pk, 'type': '批示', 'from': '虚构最高权限', 'about': '小组：A组'})
        self.assertNotIn('feedback', data)
        self.assertNotIn(TEXT, response.content.decode())
        self.assertIn('你有 1 条批示待反馈', data['message'])
        self.assertIn('https://weekly.example.invalid/my/', data['message'])
        self.assertEqual(Client().get('/api/pending', {'key': secret}).json()['pending'], 1)  # 不能带请求头时用 ?key=
        self.assertIsNotNone(QueryKey.objects.get(user=self.a).last_used_at)

    def test_since_only_reports_new_items(self):
        a = User.objects.get(pk=self.a.pk)
        self.assertTrue(querykey.status(a)['notify'])  # 不传 since：有待反馈就提醒
        since = self.instruction.created_at
        quiet = querykey.status(a, since)
        self.assertEqual((quiet['pending'], quiet['new'], quiet['notify']), (1, 0, False))

        planning.respond(a, self.instruction, 'blocked', '缺少设备')
        self.assertEqual(querykey.status(a, since)['pending'], 0)
        planning.follow_up(self.root, self.receipt(a), '设备找组长借')  # 继续批示：回到待反馈，算新的
        data = querykey.status(a, since)
        self.assertEqual((data['pending'], data['new'], data['notify']), (1, 1, True))
        self.assertEqual((data['items'][0]['type'], data['items'][0]['new']), ('继续批示', True))
        self.assertIn('虚构最高权限继续批示', data['message'])

        key = querykey.issue(a)
        checked = self.api(key.secret).json()['checked_at']
        later = self.api(key.secret, since=checked).json()
        self.assertEqual((later['pending'], later['notify']), (1, False))  # 传回上次的 checked_at：没有新的就不提醒

    def test_since_formats(self):
        moment = querykey.parse_since('2026-12-06T13:00:00 08:00')  # 地址里没编码的 + 变成了空格
        self.assertEqual(moment.utcoffset(), timedelta(hours=8))
        self.assertEqual(querykey.parse_since('2026-12-06 13:00'), querykey.parse_since('2026-12-06T05:00:00Z'))  # 不带时区按北京时间
        self.assertIsNone(querykey.parse_since(''))
        key = querykey.issue(self.a)
        response = self.api(key.secret, since='昨天')
        self.assertEqual(response.status_code, 400)
        self.assertIn('checked_at', response.json()['error'])

    def test_super_sees_new_feedback_without_notes(self):
        planning.respond(self.a, self.instruction, 'blocked', '缺少设备')
        key = querykey.issue(self.root)
        response = self.api(key.secret)
        data = response.json()
        self.assertEqual((data['pending'], data['feedback'], data['notify']), (0, 1, True))
        self.assertEqual({k: data['feedback_items'][0][k] for k in ('from', 'status', 'about')}, {'from': '虚构甲', 'status': '有困难', 'about': '小组：A组'})
        self.assertIn('1 条新反馈', data['message'])
        self.assertNotIn('缺少设备', response.content.decode())
        self.assertNotIn(TEXT, response.content.decode())
        self.assertContains(Client().get(f'/q/{key.secret}/'), '批示的新反馈')

        planning.mark_feedback_seen(self.root)
        data = self.api(key.secret).json()
        self.assertEqual((data['feedback'], data['notify']), (0, False))
        self.assertIn('暂无', data['message'])

    def test_withdrawn_instruction_is_not_counted(self):
        key = querykey.issue(self.a)
        planning.withdraw_instruction(self.root, self.instruction)
        self.assertEqual(self.api(key.secret).json()['pending'], 0)

    def test_reset_revoke_and_inactive_users_invalidate_the_key(self):
        old = querykey.issue(self.a).secret
        new = querykey.issue(self.a).secret
        self.assertNotEqual(old, new)
        self.assertEqual(self.api(old).status_code, 401)
        self.assertEqual(Client().get(f'/q/{old}/').status_code, 404)
        self.assertEqual(self.api(new).status_code, 200)
        querykey.revoke(self.a)
        self.assertEqual(self.api(new).status_code, 401)
        self.assertEqual(list(Audit.objects.filter(operator=self.a, action__startswith='query_key').values_list('action', flat=True).order_by('pk')),
                         ['query_key_create', 'query_key_reset', 'query_key_revoke'])

        key = querykey.issue(self.b).secret
        User.objects.filter(pk=self.b.pk).update(is_active=False)
        response = self.api(key)
        self.assertEqual(response.status_code, 401)
        self.assertIn('重新生成', response.json()['error'])
        self.assertEqual(self.api('').status_code, 401)

    def test_throttles(self):
        good = querykey.issue(self.a).secret
        with mock.patch.object(security, 'QUERY_BAD_LIMIT', 3):
            for _ in range(3):
                self.assertEqual(self.api('wr_wrong-key').status_code, 401)
            blocked = self.api(good)  # 猜错太多次后，同一来源连正确的也暂停
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked['Retry-After'], '600')
        with mock.patch.object(security, 'QUERY_BAD_LIMIT', 1000), mock.patch.object(security, 'QUERY_KEY_LIMIT', 2):
            self.assertEqual(self.api(good).status_code, 200)
            self.assertEqual(self.api(good).status_code, 200)
            self.assertEqual(self.api(good).status_code, 429)
            self.assertEqual(Client().get(f'/q/{good}/').status_code, 429)

    def test_skill_file_needs_login_and_contains_the_key(self):
        self.assertEqual(Client().get('/my/alerts/SKILL.md').status_code, 302)
        client = Client()
        client.force_login(self.a)
        self.assertEqual(client.get('/my/alerts/SKILL.md').status_code, 404)
        secret = querykey.issue(self.a).secret
        response = client.get('/my/alerts/SKILL.md')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        text = response.content.decode()
        self.assertIn('name: weekly-report-pending', text)
        self.assertIn(f'Authorization: Bearer {secret}', text)
        self.assertIn('https://weekly.example.invalid/api/pending', text)
        self.assertContains(client.get('/my/alerts/'), 'Authorization: Bearer')
