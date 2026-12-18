"""データモデル（Peewee）。SQLite 既定、PostgreSQL はオプション。"""
import datetime as dt
import json

from peewee import (
    BooleanField, CharField, DatabaseProxy, DateField, DateTimeField, FloatField,
    ForeignKeyField, IntegerField, Model, TextField,
)

db = DatabaseProxy()


def now():
    return dt.datetime.now().replace(microsecond=0)


class JSONField(TextField):
    def db_value(self, value):
        return json.dumps(value if value is not None else None, ensure_ascii=False)

    def python_value(self, value):
        if value is None or value == "":
            return None
        try:
            return json.loads(value)
        except ValueError:
            return None


class Base(Model):
    class Meta:
        database = db


# ---------------------------------------------------------------- 組織・設定
class Setting(Base):
    key = CharField(unique=True)
    value = JSONField(null=True)


class Department(Base):
    name = CharField()
    code = CharField(default="")
    sort = IntegerField(default=0)
    active = BooleanField(default=True)


ROLES = {
    "reporter": "報告者",
    "approver": "承認者",
    "viewer": "閲覧者",
    "admin": "管理者",
}


class User(Base):
    username = CharField(unique=True)
    name = CharField()
    kana = CharField(default="")
    email = CharField(default="")
    password_hash = CharField(default="")
    role = CharField(default="reporter")
    department = ForeignKeyField(Department, null=True, backref="users", on_delete="SET NULL")
    active = BooleanField(default=True)
    daily_required = BooleanField(default=True)   # 提出チェック（未提出）の対象か
    hourly_cost = IntegerField(default=0)         # 原価目安（円/時）。0なら全体設定
    title = CharField(default="")                 # 職種・役職（看護師、主任など）
    staff_no = CharField(default="")              # 職員番号
    created_at = DateTimeField(default=now)
    last_login = DateTimeField(null=True)
    # セキュリティ
    totp_secret = CharField(default="")
    totp_enabled = BooleanField(default=False)
    failed_logins = IntegerField(default=0)
    locked_until = DateTimeField(null=True)
    password_changed_at = DateTimeField(null=True)
    must_change_password = BooleanField(default=False)

    @property
    def role_label(self):
        return ROLES.get(self.role, self.role)

    @property
    def is_admin(self):
        return self.role == "admin"


class Session(Base):
    token = CharField(unique=True)
    user = ForeignKeyField(User, on_delete="CASCADE")
    csrf = CharField()
    created_at = DateTimeField(default=now)
    expires_at = DateTimeField()
    last_seen = DateTimeField(null=True)
    shared = BooleanField(default=False)      # 共有端末（ブラウザを閉じたら終了・短い放置時間）
    ip = CharField(default="")
    user_agent = CharField(default="")


# ---------------------------------------------------------------- マスタ（集計軸）
class MasterType(Base):
    key = CharField(unique=True)      # site / product / customer / process ...
    name = CharField()                # 現場 / 製品 / 顧客 ...
    is_customer = BooleanField(default=False)   # 顧客向け報告書の宛先に使う
    has_plan = BooleanField(default=False)      # 予定工数・予算を持つ（案件・現場）
    sort = IntegerField(default=0)


class MasterItem(Base):
    type = ForeignKeyField(MasterType, backref="items", on_delete="CASCADE")
    code = CharField(default="")
    name = CharField()
    parent = ForeignKeyField("self", null=True, backref="children", on_delete="SET NULL")
    department = ForeignKeyField(Department, null=True, on_delete="SET NULL")
    email = CharField(default="")             # 顧客の送付先
    address = CharField(default="")
    planned_hours = FloatField(default=0)
    budget = IntegerField(default=0)
    extra = JSONField(null=True)
    active = BooleanField(default=True)
    sort = IntegerField(default=0)


class UserScope(Base):
    """閲覧・承認範囲の制限。1件もなければ全体（approver/viewer/admin）。"""
    user = ForeignKeyField(User, backref="scopes", on_delete="CASCADE")
    department = ForeignKeyField(Department, null=True, on_delete="CASCADE")
    master_item = ForeignKeyField(MasterItem, null=True, on_delete="CASCADE")


# ---------------------------------------------------------------- 帳票テンプレート
KINDS = {"daily": "日報", "weekly": "週報", "monthly": "月報", "work": "作業報告", "other": "その他"}


class ReportTemplate(Base):
    name = CharField()
    kind = CharField(default="daily")
    description = TextField(default="")
    pack = CharField(default="")
    active = BooleanField(default=True)
    sort = IntegerField(default=0)
    approval_steps = JSONField(null=True)      # None=全体設定, [] =承認なし, ["課長","部長"]
    customer_report = BooleanField(default=False)
    primary_master = CharField(default="")     # 主となる集計軸 MasterType.key
    departments = JSONField(null=True)          # 利用部署ID（None=全部署）
    current_version = IntegerField(default=1)
    created_at = DateTimeField(default=now)
    # personal=個人の報告 / department=部署で1件（病棟日報・当直日誌など。部署内の誰でも書ける）
    scope = CharField(default="personal")
    # 提出ルール {"freq": "daily|weekly|monthly|none", "weekdays": [0..6], "due_days": 0,
    #            "roles": ["reporter",...], "departments": [id,...]}
    submit_rule = JSONField(null=True)
    icon = CharField(default="")
    color = CharField(default="")

    @property
    def rule(self):
        r = {"freq": "none", "weekdays": [0, 1, 2, 3, 4], "due_days": 0, "roles": [], "departments": []}
        if self.submit_rule:
            r.update(self.submit_rule)
        return r

    @property
    def kind_label(self):
        return KINDS.get(self.kind, self.kind)

    def latest(self):
        return (TemplateVersion.select()
                .where(TemplateVersion.template == self)
                .order_by(TemplateVersion.version.desc()).first())


class TemplateVersion(Base):
    template = ForeignKeyField(ReportTemplate, backref="versions", on_delete="CASCADE")
    version = IntegerField()
    schema = JSONField()          # {"fields":[...]}
    pdf_layout = JSONField(null=True)
    created_at = DateTimeField(default=now)
    created_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    note = CharField(default="")


class Phrase(Base):
    """定型文。template=None なら全帳票共通、field_key 空なら全項目。"""
    template = ForeignKeyField(ReportTemplate, null=True, on_delete="CASCADE")
    field_key = CharField(default="")
    text = TextField()
    sort = IntegerField(default=0)


# ---------------------------------------------------------------- 報告
STATUSES = {
    "draft": "下書き",
    "submitted": "提出済",
    "approved": "承認済",
    "rejected": "差し戻し",
}


class Report(Base):
    uuid = CharField(unique=True)                # オフライン送信の重複防止キー
    template = ForeignKeyField(ReportTemplate, on_delete="CASCADE")
    tversion = ForeignKeyField(TemplateVersion, on_delete="CASCADE")
    author = ForeignKeyField(User, backref="reports", on_delete="CASCADE")
    department = ForeignKeyField(Department, null=True, on_delete="SET NULL")
    master_item = ForeignKeyField(MasterItem, null=True, on_delete="SET NULL")  # 主集計軸
    report_date = DateField()
    period_end = DateField(null=True)            # 週報・月報の終了日
    title = CharField(default="")
    data = JSONField(null=True)
    work_minutes = IntegerField(default=0)
    status = CharField(default="draft")
    step = IntegerField(default=0)               # 現在の承認段階(0始まり)
    search_text = TextField(default="")
    customer_signed = BooleanField(default=False)
    created_at = DateTimeField(default=now)
    updated_at = DateTimeField(default=now)
    submitted_at = DateTimeField(null=True)
    approved_at = DateTimeField(null=True)

    @property
    def status_label(self):
        return STATUSES.get(self.status, self.status)


class ReportRevision(Base):
    report = ForeignKeyField(Report, backref="revisions", on_delete="CASCADE")
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    before = JSONField(null=True)
    after = JSONField(null=True)
    reason = CharField(default="")
    created_at = DateTimeField(default=now)


class Approval(Base):
    report = ForeignKeyField(Report, backref="approvals", on_delete="CASCADE")
    step = IntegerField()
    step_name = CharField(default="")
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    action = CharField()       # submit / approve / reject / withdraw
    comment = TextField(default="")
    created_at = DateTimeField(default=now)


class Comment(Base):
    report = ForeignKeyField(Report, backref="comments", on_delete="CASCADE")
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    body = TextField()
    reaction = CharField(default="")   # 👍 等の軽いリアクション
    created_at = DateTimeField(default=now)


class ReadMark(Base):
    """既読（上長が見たか）"""
    report = ForeignKeyField(Report, on_delete="CASCADE")
    user = ForeignKeyField(User, on_delete="CASCADE")
    created_at = DateTimeField(default=now)


class Attachment(Base):
    uuid = CharField(unique=True)
    report = ForeignKeyField(Report, null=True, backref="attachments", on_delete="CASCADE")
    field_key = CharField(default="")
    kind = CharField(default="file")    # photo / file / signature
    filename = CharField()
    stored = CharField()
    mime = CharField(default="application/octet-stream")
    size = IntegerField(default=0)
    caption = CharField(default="")
    customer_visible = BooleanField(default=True)
    uploaded_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    created_at = DateTimeField(default=now)


ISSUE_STATUSES = {"open": "未解決", "doing": "対応中", "resolved": "解決済"}


class Issue(Base):
    """問題点・申し送り。解決まで追跡し、関係者の画面に出す。"""
    report = ForeignKeyField(Report, null=True, backref="issues", on_delete="SET NULL")
    title = CharField()
    body = TextField(default="")
    category = CharField(default="")
    priority = CharField(default="normal")   # high / normal / low
    status = CharField(default="open")
    master_item = ForeignKeyField(MasterItem, null=True, on_delete="SET NULL")
    department = ForeignKeyField(Department, null=True, on_delete="SET NULL")
    assignee = ForeignKeyField(User, null=True, backref="assigned_issues", on_delete="SET NULL")
    created_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    created_at = DateTimeField(default=now)
    resolved_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    resolved_at = DateTimeField(null=True)
    resolution = TextField(default="")

    @property
    def status_label(self):
        return ISSUE_STATUSES.get(self.status, self.status)


class IssueNote(Base):
    issue = ForeignKeyField(Issue, backref="notes", on_delete="CASCADE")
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    body = TextField()
    created_at = DateTimeField(default=now)


class Pattern(Base):
    """定型パターン（よく使う入力の組み合わせ）"""
    user = ForeignKeyField(User, null=True, on_delete="CASCADE")   # None=全員共有
    template = ForeignKeyField(ReportTemplate, on_delete="CASCADE")
    name = CharField()
    data = JSONField(null=True)
    master_item = ForeignKeyField(MasterItem, null=True, on_delete="SET NULL")
    created_at = DateTimeField(default=now)


class Schedule(Base):
    """予定（案件・訪問予定）。予定から報告の下書きを作る。"""
    user = ForeignKeyField(User, backref="schedules", on_delete="CASCADE")
    date = DateField()
    start_time = CharField(default="")
    end_time = CharField(default="")
    template = ForeignKeyField(ReportTemplate, null=True, on_delete="SET NULL")
    master_item = ForeignKeyField(MasterItem, null=True, on_delete="SET NULL")
    title = CharField()
    note = TextField(default="")
    report = ForeignKeyField(Report, null=True, on_delete="SET NULL")
    created_at = DateTimeField(default=now)


class WorkTimer(Base):
    """ボタン1つの作業開始・終了"""
    user = ForeignKeyField(User, on_delete="CASCADE")
    master_item = ForeignKeyField(MasterItem, null=True, on_delete="SET NULL")
    label = CharField(default="")
    started_at = DateTimeField(default=now)
    ended_at = DateTimeField(null=True)
    report = ForeignKeyField(Report, null=True, on_delete="SET NULL")


class ShareLink(Base):
    """顧客向けの期限付き閲覧・確認リンク"""
    token = CharField(unique=True)
    report = ForeignKeyField(Report, backref="share_links", on_delete="CASCADE")
    created_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    expires_at = DateTimeField()
    revoked = BooleanField(default=False)
    view_count = IntegerField(default=0)
    confirmed_at = DateTimeField(null=True)
    confirmed_name = CharField(default="")
    created_at = DateTimeField(default=now)


class Notification(Base):
    user = ForeignKeyField(User, backref="notifications", on_delete="CASCADE")
    message = CharField()
    link = CharField(default="")
    read = BooleanField(default=False)
    created_at = DateTimeField(default=now)


class Attendance(Base):
    """勤怠打刻（CSV取込）— 日報の作業時間との乖離確認用。勤怠管理そのものではない。"""
    user = ForeignKeyField(User, on_delete="CASCADE")
    date = DateField()
    start_time = CharField(default="")
    end_time = CharField(default="")
    minutes = IntegerField(default=0)
    imported_at = DateTimeField(default=now)


class Target(Base):
    """数値目標（KPI）。帳票の数値項目について、月ごとに個人または部署の目標値を持つ。"""
    template = ForeignKeyField(ReportTemplate, on_delete="CASCADE")
    field_key = CharField()
    user = ForeignKeyField(User, null=True, on_delete="CASCADE")             # 個人目標
    department = ForeignKeyField(Department, null=True, on_delete="CASCADE")  # 部署目標
    period = CharField()            # "2026-10"
    value = FloatField(default=0)


class AuditLog(Base):
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    username = CharField(default="")
    action = CharField()
    target = CharField(default="")
    detail = TextField(default="")
    ip = CharField(default="")
    created_at = DateTimeField(default=now, index=True)


ALL_MODELS = [
    Setting, Department, User, MasterType, MasterItem, UserScope, Session,
    ReportTemplate, TemplateVersion, Phrase, Report, ReportRevision, Approval,
    Comment, ReadMark, Attachment, Issue, IssueNote, Pattern, Schedule, WorkTimer,
    ShareLink, Notification, Attendance, Target, AuditLog,
]
