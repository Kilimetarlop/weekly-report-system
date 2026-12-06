# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# Copyright (c) 2026 Kilimetarlop. All rights reserved except as licensed.
"""2026-11-23 批示对话：批示 → 回答 → 继续批示 → 再回答，不限轮数；每位收件人单独一串，只有原批示人能继续批示。全部为虚构数据。"""
from datetime import date, timedelta
from django.core.exceptions import PermissionDenied
from django.test import TransactionTestCase
from django.utils import timezone
from reports import planning
from reports.domain import RuleError
from reports.models import Group, GroupMembership as M, Instruction, InstructionMessage, InstructionReceipt, User
from reports.services import ensure_obligations, period_for
from .test_domain import instant

PASSWORD = 'Test-only-Password-892!'
EARLY = date(2026, 10, 3)


class InstructionThreadTests(TransactionTestCase):
    def setUp(self):
        def make(key, name, order, **extra):
            return User.objects.create_user(f'{key}@example.invalid', PASSWORD, name=name, sort_order=order, created_at=instant(15), **extra)
        self.root = make('root', '虚构最高权限', 0, is_staff=True)
        self.other_root = make('root2', '虚构第二位最高权限', 1, is_staff=True)
        self.lead = make('lead', '虚构组长', 2)
        self.a = make('a', '虚构甲', 3)
        self.b = make('b', '虚构乙', 4)
        self.A = Group.objects.create(name='A组', sort_order=1)
        M.objects.create(user=self.lead, group=self.A, role=M.LEADER, start=EARLY)
        M.objects.create(user=self.a, group=self.A, role=M.MEMBER, start=EARLY)
        M.objects.create(user=self.b, group=self.A, role=M.MEMBER, start=EARLY)
        ensure_obligations(period_for())
        self.instruction = planning.create_instruction(self.root, Instruction.GROUP, '本月完成数据采集', group=self.A)

    def login(self, user):
        self.client.force_login(user)
        return self.client

    def receipt(self, user):
        return InstructionReceipt.objects.get(instruction=self.instruction, user=user)

    def thread(self, user):
        return [(m.author_id, m.status, m.text) for m in self.receipt(user).messages.all()]

    def test_unlimited_rounds(self):
        a_receipt = self.receipt(self.a)
        for round_no in range(1, 5):
            self.login(self.a).post(f'/instructions/{self.instruction.pk}/feedback/', {'status': 'blocked', 'note': f'第{round_no}轮困难', 'next': '/'})
            self.assertEqual([r.pk for r in planning.new_feedback(self.root)], [a_receipt.pk])
            response = self.login(self.root).post(f'/instructions/receipts/{a_receipt.pk}/followup/', {'text': f'第{round_no}轮继续批示', 'next': '/'})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(planning.new_feedback(self.root), [])  # 批示人回过了，不再算新反馈
            fresh = self.receipt(self.a)
            self.assertIsNone(fresh.read_at)  # 回到收件人的“待反馈”
        self.login(self.a).post(f'/instructions/{self.instruction.pk}/feedback/', {'status': 'done', 'note': '已经解决', 'next': '/'})
        thread = self.thread(self.a)
        self.assertEqual(len(thread), 9)
        self.assertEqual(thread[0], (self.a.pk, 'blocked', '第1轮困难'))
        self.assertEqual(thread[1], (self.root.pk, '', '第1轮继续批示'))
        self.assertEqual(thread[-1], (self.a.pk, 'done', '已经解决'))
        fresh = self.receipt(self.a)
        self.assertEqual((fresh.status, fresh.note, fresh.seen_by_author), ('done', '已经解决', False))  # 收件记录始终是最新回答
        self.assertIsNotNone(fresh.read_at)

    def test_follow_up_returns_to_recipient_home(self):
        planning.respond(self.a, self.instruction, 'noted', '收到')
        home = self.login(self.a).get('/')
        self.assertEqual(home.context['unread'], [])
        self.assertContains(home, '继续回答')
        planning.follow_up(self.root, self.receipt(self.a), '请周五前给出采集清单')
        home = self.client.get('/')
        self.assertEqual([i.pk for i in home.context['unread']], [self.instruction.pk])
        self.assertEqual(home.context['unread_count'], 1)
        body = home.content.decode()
        for text in ['收到', '请周五前给出采集清单', '虚构最高权限 · 继续批示', 'value="done"']:
            self.assertIn(text, body)
        self.assertLess(body.index('收到'), body.index('请周五前给出采集清单'))  # 按时间顺序
        self.assertNotIn('<summary>继续回答</summary>', body)  # 等待回答时按钮直接显示

    def test_each_recipient_has_a_private_thread(self):
        planning.respond(self.a, self.instruction, 'blocked', '甲的私下困难')
        planning.respond(self.b, self.instruction, 'done', '乙已完成')
        planning.follow_up(self.root, self.receipt(self.a), '只回复甲')
        self.assertEqual(self.thread(self.b), [(self.b.pk, 'done', '乙已完成')])
        self.assertIsNotNone(self.receipt(self.b).read_at)
        page_b = self.login(self.b).get('/').content.decode()
        self.assertNotIn('甲的私下困难', page_b)
        self.assertNotIn('只回复甲', page_b)
        page_a = self.login(self.a).get('/').content.decode()
        self.assertNotIn('乙已完成', page_a)
        listing = self.login(self.root).get('/instructions/')
        for text in ['甲的私下困难', '只回复甲', '乙已完成', '等待回答']:
            self.assertContains(listing, text)

    def test_only_the_original_author_can_follow_up(self):
        receipt = self.receipt(self.a)
        url = f'/instructions/receipts/{receipt.pk}/followup/'
        self.assertEqual(self.login(self.other_root).post(url, {'text': '我也说一句'}).status_code, 403)
        self.assertEqual(self.login(self.lead).post(url, {'text': '组长插话'}).status_code, 403)
        self.assertEqual(self.login(self.a).post(url, {'text': '自己批示'}).status_code, 403)
        self.assertFalse(InstructionMessage.objects.exists())
        listing = self.login(self.other_root).get('/instructions/')
        self.assertNotContains(listing, f'action="{url}"')  # 另一位最高权限只能看
        self.assertContains(self.login(self.root).get('/instructions/'), f'action="{url}"')
        with self.assertRaises(RuleError):
            planning.follow_up(self.root, receipt, '   ')
        with self.assertRaises(RuleError):
            planning.follow_up(self.root, receipt, '长' * 2001)
        planning.withdraw_instruction(self.root, self.instruction)
        with self.assertRaises(PermissionDenied):
            planning.follow_up(self.root, receipt, '撤回后不能再批示')

    def test_feedback_before_this_update_becomes_the_first_round(self):
        # 模拟上线前的旧反馈：只写在收件记录上，没有对话记录
        old_time = timezone.now() - timedelta(days=3)
        InstructionReceipt.objects.filter(pk=self.receipt(self.a).pk).update(status='blocked', note='旧版反馈：缺设备', responded_at=old_time, read_at=old_time, seen_by_author=True)
        listing = self.login(self.root).get('/instructions/')
        self.assertContains(listing, '旧版反馈：缺设备')
        planning.follow_up(self.root, self.receipt(self.a), '设备已经到了')
        planning.respond(self.a, self.instruction, 'done', '已用新设备完成')
        thread = list(self.receipt(self.a).messages.all())
        self.assertEqual([(m.author_id, m.status, m.text) for m in thread], [(self.a.pk, 'blocked', '旧版反馈：缺设备'), (self.root.pk, '', '设备已经到了'), (self.a.pk, 'done', '已用新设备完成')])
        self.assertEqual(thread[0].created_at, old_time)

    def test_follow_up_from_new_feedback_card(self):
        planning.respond(self.a, self.instruction, 'blocked', '缺设备')
        receipt = self.receipt(self.a)
        page = self.login(self.root).get('/')
        self.assertContains(page, f'action="/instructions/receipts/{receipt.pk}/followup/"')
        self.client.post(f'/instructions/receipts/{receipt.pk}/followup/', {'text': '先借隔壁组的', 'next': '/'})
        self.assertEqual(self.client.get('/').context['feedback'], [])

    def test_long_threads_fold_earlier_rounds(self):
        for n in range(3):
            planning.respond(self.a, self.instruction, 'noted', f'回答{n}')
            planning.follow_up(self.root, self.receipt(self.a), f'批示{n}')
        page = self.login(self.a).get('/')
        self.assertContains(page, '前面还有 3 条')

    def test_old_instruction_with_new_follow_up_is_not_lost(self):
        planning.respond(self.a, self.instruction, 'noted')
        for n in range(35):
            planning.create_instruction(self.root, Instruction.GROUP, f'其他批示{n}', group=self.A)
            planning.respond(self.a, Instruction.objects.get(text=f'其他批示{n}'), 'noted')
        planning.follow_up(self.root, self.receipt(self.a), '回到最早那条')
        home = self.login(self.a).get('/')
        self.assertEqual([i.pk for i in home.context['unread']], [self.instruction.pk])
