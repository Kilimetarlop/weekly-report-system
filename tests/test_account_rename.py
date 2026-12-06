# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# Copyright (c) 2026 Kilimetarlop. All rights reserved except as licensed.
"""2026-11-23 成员管理：改姓名和登录账号、在网页上新建最高权限账号。全部为虚构数据。"""
from django.test import Client, TransactionTestCase
from reports import accounts, planning
from reports.domain import RuleError
from reports.models import Audit, Group, GroupMembership as M, Instruction, Obligation, User
from reports.services import ensure_obligations, period_for
from .test_domain import instant

PASSWORD = 'Test-only-Password-892!'


class AccountRenameTests(TransactionTestCase):
    def setUp(self):
        self.root = User.objects.create_user('LabAdmin', PASSWORD, name='LabAdmin', is_staff=True, created_at=instant(15))
        self.member = User.objects.create_user('member01', PASSWORD, name='虚构成员', created_at=instant(15))
        self.group = Group.objects.create(name='A组', sort_order=1)
        M.objects.create(user=self.member, group=self.group, role=M.MEMBER, start=period_for().start)

    def login_as(self, account, password=PASSWORD):
        client = Client()
        return client, client.post('/login/', {'username': account, 'password': password})

    def test_super_renames_itself_and_creates_a_new_admin_with_the_old_account(self):
        """常见做法：原管理账号改成“新管理员”（密码不变），再用原来的登录名新建一个最高权限账号。"""
        instruction = planning.create_instruction(self.root, Instruction.GROUP, '请周五前汇报', group=self.group)
        client, _ = self.login_as('LabAdmin')
        response = client.post('/manage/members/', {'action': 'rename', 'user': self.root.pk, 'name': '新管理员', 'account': '新管理员'}, follow=True)
        self.assertContains(response, '登录账号由 LabAdmin 改为 新管理员，密码不变')
        self.assertEqual(client.get('/').status_code, 200)  # 改名后当前登录不受影响
        response = client.post('/manage/members/', {'action': 'create', 'name': 'LabAdmin', 'account': 'LabAdmin', 'password': 'Demo-Pass-2026!', 'identity': 'super'}, follow=True)
        self.assertContains(response, '已创建账号 LabAdmin（最高权限）')

        renamed, new_admin = User.objects.get(pk=self.root.pk), User.objects.get(account='LabAdmin')
        self.assertEqual((renamed.name, renamed.account, renamed.is_staff), ('新管理员', '新管理员', True))
        self.assertTrue(renamed.check_password(PASSWORD))  # 密码不变
        self.assertTrue(new_admin.is_staff)
        self.assertNotEqual(new_admin.pk, renamed.pk)
        self.assertEqual(Instruction.objects.get(pk=instruction.pk).author_id, renamed.pk)  # 以前的批示归新管理员

        _, ok = self.login_as('新管理员')
        self.assertEqual(ok.status_code, 302)
        _, ok = self.login_as('LabAdmin', 'Demo-Pass-2026!')
        self.assertEqual(ok.status_code, 302)
        _, old = self.login_as('LabAdmin', PASSWORD)  # 原来的密码登不上新账号
        self.assertEqual(old.status_code, 200)
        home = self.login_as('member01')[0].get('/')
        self.assertContains(home, '新管理员')  # 组员看到的批示人是新管理员
        self.assertTrue(Audit.objects.filter(action='rename_account', metadata__old_account='LabAdmin', metadata__account='新管理员').exists())
        self.assertTrue(Audit.objects.filter(action='create_super', metadata__account='LabAdmin').exists())

    def test_new_super_account_does_not_write_reports(self):
        user = accounts.create_member(self.root, '第二管理员', 'admin2', 'Another-Pass-2026', identity=accounts.SUPER, grade='2024', topic='不该保存')
        self.assertTrue(user.is_staff)
        self.assertEqual((user.grade, user.topic), (None, ''))
        ensure_obligations(period_for())
        self.assertFalse(Obligation.objects.filter(user=user).exists())

    def test_rename_member_keeps_password_and_groups(self):
        accounts.rename_account(self.root, self.member, '虚构新名字', 'newname01')
        member = User.objects.get(pk=self.member.pk)
        self.assertEqual((member.name, member.account), ('虚构新名字', 'newname01'))
        self.assertTrue(member.check_password(PASSWORD))
        self.assertTrue(M.objects.filter(user=member, group=self.group).exists())
        self.assertEqual(self.login_as('member01')[1].status_code, 200)  # 旧账号登不上
        self.assertEqual(self.login_as('NewName01')[1].status_code, 302)  # 账号不区分大小写

    def test_rename_rejects_taken_or_blank_accounts(self):
        with self.assertRaises(RuleError):
            accounts.rename_account(self.root, self.member, '虚构成员', 'labadmin')  # 大小写不同也算重名
        with self.assertRaises(RuleError):
            accounts.rename_account(self.root, self.member, '', 'member01')
        with self.assertRaises(RuleError):
            accounts.rename_account(self.root, self.member, '虚构成员', 'has space')
        self.assertEqual(User.objects.get(pk=self.member.pk).account, 'member01')
        accounts.rename_account(self.root, self.member, '虚构成员', 'member01')  # 没有改动：不报错、不记审计
        self.assertFalse(Audit.objects.filter(action='rename_account').exists())

    def test_only_super_can_rename_or_create_super(self):
        client, _ = self.login_as('member01')
        self.assertEqual(client.post('/manage/members/', {'action': 'rename', 'user': self.member.pk, 'name': 'x', 'account': 'x'}).status_code, 403)
        self.assertEqual(client.post('/manage/members/', {'action': 'create', 'name': 'x', 'account': 'x', 'password': 'Another-Pass-2026', 'identity': 'super'}).status_code, 403)
        self.assertEqual(User.objects.filter(is_staff=True).count(), 1)

    def test_members_page_shows_rename_and_super_option_in_edit_mode(self):
        client, _ = self.login_as('LabAdmin')
        page = client.get('/manage/members/')
        self.assertNotContains(page, 'value="rename"')
        client.post('/mode/', {'mode': 'edit', 'next': '/manage/members/'})
        page = client.get('/manage/members/')
        self.assertContains(page, 'value="rename"', count=2)
        self.assertContains(page, '<option value="super">最高权限')
