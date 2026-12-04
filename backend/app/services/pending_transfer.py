"""待转接办理单领域服务。

业务背景
--------
已确认的咨询主题暂时没有符合「主题 + 技能」的可用坐席时，客服可以先登记一张
「待转接办理单」保留办理，并写明原主题与等候来历；等匹配坐席恢复在线或主管
人工调度时，系统向接收坐席发出接单通知（确认请求）并暂留一个名额。

关键不变量（对应 Q6/Q7 场景验收）
----------------------------------
1. 只有同时符合本次主题与技能组的「已确认 + 在线」坐席可以接手；匹配不到时
   给出可说明原因，且绝不占用其他技能组的名额。
2. 一张办理单同一次受理只有一个生效中的确认请求：自动席位恢复与主管人工调度
   最多生效一个；重试 / 回包中断后重试只返回同一次受理，不重复占同一席位容量。
3. 办理单快照保存「原主题」与「等候来历」；后续改判只追加改判记录，不抹掉
   原份派单与历史确认请求。
4. 必须由被通知的接收坐席实际确认才接手；确认后把来源咨询归属到该坐席并按
   「咨询登记里已归属且在办」的记录结算工作量，暂留名额转为实际在办。
5. 确认请求有超时；超时后暂留名额释放，办理单可重新领取并实际转接。
6. 坐席容量 = 服务上限 - 已归属且在办的咨询数 - 未完成转接的暂留名额，
   容量查询同时返回最近一次确认请求的办理状态与实际已占用余量。

存储复用 app.store 的 modules 表（JSON 行），新模块 key 为 ``pending_transfer``。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.services.base import BaseModuleService
from app.store import store

MODULE = "pending_transfer"
ENTITY = "待转接办理单"

# 办理单主状态：待转接（保留中）→ 通知中（已发接单通知，待坐席确认）→ 已接手；
# 已取消为终态。确认请求超时只把请求置为「已过期」并让单子回到「待转接」，
# 以便过期后重新领取（可续办）。
ORDER_STATUSES = ["待转接", "通知中", "已接手", "已取消"]
REQUEST_STATUSES = ["待确认", "已确认", "已过期", "已拒绝", "失败"]

# 咨询登记中视为「已归属且在办」的状态（已撤回不计工作量）。
IN_PROGRESS_INQUIRY_STATUSES = ("草稿", "待确认", "已确认")

DEFAULT_TTL_SECONDS = 300
RESERVED_SLOTS_PER_REQUEST = 1

# 坐席行上可能承载主题适配关系的字段（schemas 无固定字段，JSON 行允许扩展）。
TOPIC_AGENT_FIELDS = (
    "负责主题", "承接主题", "擅长主题", "服务主题", "适配主题", "对应主题", "主题",
)
SKILL_INPUT_FIELDS = ("所需技能", "技能要求", "技能", "技能组")
TOPIC_INPUT_FIELDS = ("原主题", "主题", "意图类别", "确认主题", "咨询主题")
REF_INPUT_FIELDS = ("咨询编号", "来源咨询编号", "原咨询编号", "咨询单号", "Q编号")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: Any, default: datetime | None = None) -> datetime | None:
    """宽容解析时间字符串；naive 时间按 UTC 处理。"""
    if value is None or value == "":
        return default
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            dt = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            if dt is None:
                # 容错：query 参数里 ISO 偏移的 '+' 会被解码成空格，
                # 形如 '2026-12-04T09:02:00 00:00'，补回偏移分隔符。
                import re

                match = re.match(
                    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})\s+([+-]?\d{2}:\d{2})$",
                    text,
                )
                if match:
                    candidate = f"{match.group(1)}{match.group(2) if match.group(2).startswith(('+', '-')) else '+' + match.group(2)}"
                    dt = datetime.fromisoformat(candidate)
            if dt is None:
                raise ValueError(f"无法解析时间: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def format_time(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def split_topics(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    import re

    return [part.strip() for part in re.split(r"[,，、/;；|]", str(value)) if part.strip()]


class PendingTransferService(BaseModuleService):
    """待转接办理单的登记、调度、确认、超时释放与容量核算。"""

    MODULE = MODULE
    ENTITY = ENTITY
    LIST_FIELDS = [
        "受理编号", "咨询编号", "原主题", "所需技能", "等候来历", "创建人",
        "创建时间", "接手坐席", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["原主题"]
    STATUS_ORDER = ORDER_STATUSES
    ACTION_RULES = {
        "保留办理": "待转接",
        "发出接单通知": "通知中",
        "自动席位恢复": "通知中",
        "主管人工调度": "通知中",
        "重试转接": "通知中",
        "确认接手": "已接手",
        "过期释放": "待转接",
        "重新领取": "通知中",
        "取消办理": "已取消",
    }
    NEGATIVE_ACTIONS = ["取消办理"]

    def __init__(self, clock: Callable[[], datetime] | None = None,
                 default_ttl_seconds: int = DEFAULT_TTL_SECONDS):
        super().__init__()
        self._clock = clock or now_utc
        self.default_ttl_seconds = int(default_ttl_seconds)

    # ------------------------------------------------------------------ #
    # 基础工具
    # ------------------------------------------------------------------ #
    def _now(self, as_of: Any = None) -> datetime:
        if as_of is None:
            return self._clock()
        return parse_time(as_of, default=self._clock())

    @staticmethod
    def _event(now: datetime, action: str, detail: str, **extra: Any) -> dict[str, Any]:
        event = {"时间": format_time(now), "动作": action, "详情": detail}
        event.update(extra)
        return event

    def _append_event(self, order: dict[str, Any], now: datetime,
                      action: str, detail: str, **extra: Any) -> None:
        order.setdefault("事件日志", []).append(self._event(now, action, detail, **extra))

    @staticmethod
    def _parse_cap(value: Any) -> int:
        try:
            return max(0, int(str(value or "20").strip()))
        except (TypeError, ValueError):
            return 20

    def _find_agent_by_name(self, name: Any) -> dict[str, Any] | None:
        key = str(name or "").strip()
        if not key:
            return None
        return next(
            (a for a in store.rows("agent")
             if str(a.get("坐席姓名", "")).strip() == key
             or str(a.get("登记编号", "")).strip() == key),
            None,
        )

    def _agent_by_ref(self, agent_ref: Any) -> dict[str, Any] | None:
        if agent_ref is None or agent_ref == "":
            return None
        if isinstance(agent_ref, int) or str(agent_ref).isdigit():
            agent = next(
                (a for a in store.rows("agent") if int(a.get("id", -1)) == int(agent_ref)),
                None,
            )
            if agent is not None:
                return agent
        return self._find_agent_by_name(agent_ref)

    @staticmethod
    def _ref_matches(order: dict[str, Any], ref: Any) -> bool:
        if ref is None:
            return True
        if isinstance(ref, int) or str(ref).isdigit():
            if int(order.get("id", -1)) == int(ref):
                return True
        key = str(ref)
        return key in {
            str(order.get("受理编号", "")),
            str(order.get("登记编号", "")),
            str(order.get("咨询编号", "")),
            str(order.get("来源咨询编号", "")),
        }

    def _find_order_row(self, ref: Any, rows: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        rows = store.rows(MODULE) if rows is None else rows
        if ref is None:
            return None
        if isinstance(ref, int) or str(ref).isdigit():
            by_id = next((o for o in rows if int(o.get("id", -1)) == int(ref)), None)
            if by_id is not None:
                return by_id
        key = str(ref)
        return next(
            (o for o in rows if key in {
                str(o.get("受理编号", "")),
                str(o.get("登记编号", "")),
                str(o.get("咨询编号", "")),
                str(o.get("来源咨询编号", "")),
            }),
            None,
        )

    def get_order(self, ref: Any) -> dict[str, Any] | None:
        """按 id / 受理编号 / 咨询编号（如 Q6）查办理单。"""
        return self._find_order_row(ref)

    # ------------------------------------------------------------------ #
    # 主题 / 技能匹配
    # ------------------------------------------------------------------ #
    def _resolve_skill(self, topic: str, values: dict[str, Any] | None = None) -> str:
        for field in SKILL_INPUT_FIELDS:
            value = (values or {}).get(field)
            if value is not None and str(value).strip():
                return str(value).strip()
        # 路由规则：主题 -> 目标坐席 -> 该坐席技能组，作为主题所需技能的来源。
        for rule in store.rows("routing"):
            if rule.get("status") == "已确认" and str(rule.get("意图类别", "")).strip() == topic:
                agent = self._find_agent_by_name(rule.get("目标坐席"))
                if agent and str(agent.get("技能组") or "").strip():
                    return str(agent["技能组"]).strip()
        return ""

    def _topic_bindings_exist(self, topic: str) -> bool:
        """领域里是否存在显式的「主题 -> 坐席」绑定（路由或坐席主题字段）。"""
        if any(r.get("status") == "已确认"
               and str(r.get("意图类别", "")).strip() == topic
               and str(r.get("目标坐席") or "").strip()
               for r in store.rows("routing")):
            return True
        for agent in store.rows("agent"):
            for field in TOPIC_AGENT_FIELDS:
                if split_topics(agent.get(field)):
                    return True
        return False

    def agent_matches_topic(self, agent: dict[str, Any], topic: str) -> bool:
        """坐席是否承接该主题。

        显式绑定（坐席主题字段 / 已确认路由规则指名）优先；若整个领域都没有为
        该主题配置绑定，则技能组匹配即视为主题能力匹配，避免漏派。
        """
        topic = str(topic or "").strip()
        if not topic:
            return True
        for field in TOPIC_AGENT_FIELDS:
            if topic in split_topics(agent.get(field)):
                return True
        name = str(agent.get("坐席姓名", "")).strip()
        if any(r.get("status") == "已确认"
               and str(r.get("意图类别", "")).strip() == topic
               and str(r.get("目标坐席") or "").strip() == name
               for r in store.rows("routing")):
            return True
        if not self._topic_bindings_exist(topic):
            return True
        return False

    def agent_eligibility(self, agent: dict[str, Any], order: dict[str, Any]) -> tuple[bool, str]:
        """返回 (是否可接手, 不可接手原因)。只认本次主题 + 技能，绝不跨组。"""
        if agent.get("status") != "已确认":
            return False, f"坐席「{agent.get('坐席姓名')}」档案未确认，不能接手"
        if str(agent.get("在线状态", "")).strip() != "在线":
            return False, f"坐席「{agent.get('坐席姓名')}」当前为「{agent.get('在线状态') or '未知'}」，不是可用在线席位"
        skill = str(order.get("所需技能") or "").strip()
        group = str(agent.get("技能组") or "").strip()
        if skill and group != skill:
            return False, f"坐席技能组「{group}」与本次所需技能「{skill}」不符，不能占用别组名额"
        if not self.agent_matches_topic(agent, order.get("原主题", "")):
            return False, f"坐席「{agent.get('坐席姓名')}」未承接主题「{order.get('原主题')}」"
        return True, ""

    def eligible_agents(self, order: dict[str, Any], *, only_online: bool = True) -> list[dict[str, Any]]:
        result = []
        for agent in store.rows("agent"):
            if only_online and str(agent.get("在线状态", "")).strip() != "在线":
                continue
            ok, _ = self.agent_eligibility(agent, order)
            if ok:
                result.append(agent)
        return result

    def choose_candidate(self, order: dict[str, Any], now: datetime) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
        """在符合主题+技能的在线坐席中选有余量者；优先路由指名坐席，否则余量最大。"""
        candidates = self.eligible_agents(order)
        topic = str(order.get("原主题", ""))
        skill = str(order.get("所需技能") or "").strip()
        if not candidates:
            # 空态必须能说明原因：列出同技能组坐席的档案/在线状态，并强调未跨组占额。
            same_skill = [
                a for a in store.rows("agent")
                if a.get("status") == "已确认" and (not skill or str(a.get("技能组") or "").strip() == skill)
            ]
            states = "、".join(
                f"{a.get('坐席姓名')}〔{a.get('技能组')}·{a.get('在线状态') or '状态未知'}〕"
                for a in same_skill[:10]
            ) or "无"
            return None, None, (
                f"已确认主题「{topic}」所需技能「{skill or '未指定'}」当前没有同时符合主题与技能的"
                f"已确认在线坐席；同技能组坐席现状：{states}。本次不会占用其他技能组的名额。"
            )
        capacities = [(a, self._capacity_for(a, now)) for a in candidates]
        with_slots = [(a, c) for a, c in capacities if c["剩余名额"] >= RESERVED_SLOTS_PER_REQUEST]
        if not with_slots:
            a, c = max(capacities, key=lambda item: item[1]["剩余名额"])
            return a, c, (
                f"符合主题与技能的坐席均无剩余名额（如「{a.get('坐席姓名')}」"
                f"上限 {c['服务上限']}、在办 {c['在办咨询数']}、暂留 {c['预留名额']}、剩余 {c['剩余名额']}）"
            )
        preferred_names = {
            str(r.get("目标坐席", "")).strip()
            for r in store.rows("routing")
            if r.get("status") == "已确认" and str(r.get("意图类别", "")).strip() == topic
        }
        routed = [item for item in with_slots if str(item[0].get("坐席姓名", "")).strip() in preferred_names]
        pool = routed or with_slots
        agent, capacity = max(pool, key=lambda item: (item[1]["剩余名额"], -int(item[0].get("id", 0))))
        return agent, capacity, ""

    # ------------------------------------------------------------------ #
    # 容量核算：工作量只认咨询登记中已归属且在办的记录 + 未完成转接的暂留
    # ------------------------------------------------------------------ #
    def _in_progress_inquiries(self, agent_name: str) -> list[dict[str, Any]]:
        name = str(agent_name or "").strip()
        if not name:
            return []
        return [
            q for q in store.rows("inquiry")
            if str(q.get("负责人") or "").strip() == name
            and q.get("status") != "已撤回"
            and str(q.get("status") or "草稿") in IN_PROGRESS_INQUIRY_STATUSES
        ]

    @staticmethod
    def _request_due(request: dict[str, Any], now: datetime) -> bool:
        if request.get("状态") != "待确认":
            return False
        expires = parse_time(request.get("到期时间"))
        return expires is not None and expires <= now

    def _active_requests_for_agent(self, agent: dict[str, Any], now: datetime) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        agent_id = int(agent.get("id", -1))
        agent_name = str(agent.get("坐席姓名", "")).strip()
        found: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for order in store.rows(MODULE):
            for req in order.get("确认请求", []):
                if req.get("状态") != "待确认" or self._request_due(req, now):
                    continue
                if int(req.get("坐席id") or -1) == agent_id or str(req.get("坐席姓名", "")).strip() == agent_name:
                    found.append((order, req))
        return found

    def _reservation_view(self, order: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
        return {
            "受理编号": order.get("受理编号"),
            "咨询编号": order.get("咨询编号", ""),
            "原主题": order.get("原主题"),
            "所需技能": order.get("所需技能"),
            "请求id": req.get("请求id"),
            "渠道": req.get("渠道"),
            "调度方式": req.get("调度方式"),
            "请求状态": req.get("状态"),
            "回包状态": req.get("回包状态"),
            "发出时间": req.get("发出时间"),
            "到期时间": req.get("到期时间"),
            "占用名额": int(req.get("占用名额", RESERVED_SLOTS_PER_REQUEST) or RESERVED_SLOTS_PER_REQUEST),
            "办理位置": req.get("办理位置"),
        }

    def _capacity_for(self, agent: dict[str, Any], now: datetime) -> dict[str, Any]:
        cap = self._parse_cap(agent.get("服务上限"))
        name = str(agent.get("坐席姓名", "")).strip()
        inquiries = self._in_progress_inquiries(name)
        reservations = self._active_requests_for_agent(agent, now)
        reserved_slots = sum(
            int(req.get("占用名额", RESERVED_SLOTS_PER_REQUEST) or RESERVED_SLOTS_PER_REQUEST)
            for _, req in reservations
        )
        used = len(inquiries)
        occupied = used + reserved_slots
        remaining = cap - occupied
        return {
            "坐席id": agent.get("id"),
            "坐席姓名": name,
            "技能组": agent.get("技能组", ""),
            "在线状态": agent.get("在线状态", ""),
            "服务上限": cap,
            "在办咨询数": used,
            "在办咨询": [
                {
                    "id": q.get("id"),
                    "登记编号": q.get("登记编号", ""),
                    "用户编号": q.get("用户编号", ""),
                    "咨询内容": q.get("咨询内容", ""),
                    "status": q.get("status", ""),
                }
                for q in inquiries
            ],
            "暂留转接数": len(reservations),
            "预留名额": reserved_slots,
            "已占用名额": occupied,
            "剩余名额": remaining,
            "名额可用": remaining >= RESERVED_SLOTS_PER_REQUEST,
            "暂留明细": [self._reservation_view(o, r) for o, r in reservations],
        }

    def agent_capacity(self, agent_ref: Any, *, now: Any = None) -> dict[str, Any] | None:
        """查询单个坐席的容量与已暂留名额（坐席管理用）。"""
        agent = self._agent_by_ref(agent_ref)
        if agent is None:
            return None
        return self._capacity_for(agent, self._now(now))

    def agent_capacity_board(self, *, skill: str | None = None, now: Any = None) -> list[dict[str, Any]]:
        """坐席管理容量看板：每个坐席的余量及留给未完成转接的名额。"""
        moment = self._now(now)
        board = []
        for agent in store.rows("agent"):
            if skill and str(agent.get("技能组", "")).strip() != str(skill).strip():
                continue
            board.append(self._capacity_for(agent, moment))
        board.sort(key=lambda c: (c["技能组"], -c["剩余名额"], str(c["坐席姓名"])))
        return board

    # ------------------------------------------------------------------ #
    # 登记待转接办理单（先保留办理）
    # ------------------------------------------------------------------ #
    def create_order(self, values: dict[str, Any], *, idempotency_key: str | None = None,
                     now: Any = None) -> tuple[dict[str, Any] | None, list[str]]:
        """登记一张待转接办理单。

        兼容通用资源服务的 ``(entry, missing)`` 返回约定；同时支持按显式
        受理编号 / 幂等键去重，重复提交只返回同一次受理。
        """
        topic = ""
        for field in TOPIC_INPUT_FIELDS:
            topic = str(values.get(field) or "").strip()
            if topic:
                break
        if not topic:
            return None, ["原主题"]

        inquiry_ref = ""
        for field in REF_INPUT_FIELDS:
            inquiry_ref = str(values.get(field) or "").strip()
            if inquiry_ref:
                break
        code = str(values.get("受理编号") or values.get("单号") or values.get("办理单号") or "").strip()
        key = idempotency_key or str(values.get("幂等键") or "").strip() or None
        moment = self._now(now)
        creator = str(values.get("创建人") or values.get("发送方") or values.get("客服")
                      or values.get("负责人") or "客服工作台").strip()

        with store.edit(MODULE):
            rows = store.rows(MODULE)
            if code:
                existing = self._find_order_row(code, rows)
                if existing is not None:
                    return existing, []
            if key:
                existing = next((o for o in rows if str(o.get("幂等键") or "") == key), None)
                if existing is not None:
                    return existing, []

            order_id = max((int(o.get("id", 0)) for o in rows), default=0) + 1
            if not code:
                code = f"PT-{order_id:04d}"
            skill = self._resolve_skill(topic, values)
            origin = str(values.get("等候来历") or values.get("来历") or "").strip()
            if not origin:
                skill_part = f"技能「{skill}」" if skill else "对应技能"
                origin = (
                    f"客服已选中确认主题「{topic}」并保留办理；当前暂无同时符合该主题与{skill_part}的"
                    f"可用坐席，等待匹配席位恢复或人工调度后接手。"
                )
            order = {
                "id": order_id,
                "受理编号": code,
                "登记编号": str(values.get("登记编号") or code),
                "咨询编号": inquiry_ref or str(values.get("咨询编号") or ""),
                "来源咨询id": values.get("来源咨询id"),
                "咨询内容": str(values.get("咨询内容") or ""),
                "原主题": topic,
                "主题来源": str(values.get("主题来源") or "已确认咨询主题"),
                "主题确认状态": str(values.get("主题确认状态") or "已确认"),
                "所需技能": skill,
                "等候来历": origin,
                "创建人": creator,
                "创建时间": format_time(moment),
                "接手坐席": "",
                "接手时间": "",
                "负责人": str(values.get("负责人") or creator),
                "生效版本": str(values.get("生效版本") or "v1.0"),
                "备注说明": str(values.get("备注说明") or ""),
                "status": "待转接",
                "pending": True,
                "abnormal": False,
                "幂等键": key or "",
                "当前请求id": None,
                "预留坐席": None,
                "预留坐席id": None,
                "预留名额": 0,
                "预留到期时间": None,
                "确认请求": [],
                "改判记录": [],
                "事件日志": [],
            }
            self._append_event(
                order, moment, "保留办理",
                f"待转接办理单 {code} 已登记并保留，原主题「{topic}」，"
                f"所需技能「{skill or '未指定'}」，等候来历：{origin}",
            )
            rows.append(order)
            return order, []

    # 通用资源路由 / BaseModuleService 约定的入口
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:  # type: ignore[override]
        return self.create_order(values)

    # ------------------------------------------------------------------ #
    # 确认请求（接单通知）与超时
    # ------------------------------------------------------------------ #
    def _live_request(self, order: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        """当前仍生效（待确认且未过期）的确认请求。"""
        current_id = order.get("当前请求id")
        candidates = order.get("确认请求", [])
        if current_id:
            current = next((r for r in candidates if r.get("请求id") == current_id), None)
            if current is not None and current.get("状态") == "待确认" and not self._request_due(current, now):
                return current
        for req in reversed(candidates):
            if req.get("状态") == "待确认" and not self._request_due(req, now):
                return req
        return None

    def _refresh_expiry(self, order: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
        """把到期的待确认请求置为已过期并释放暂留指针，返回本次过期的请求。"""
        expired: list[dict[str, Any]] = []
        for req in order.get("确认请求", []):
            if req.get("状态") == "待确认" and self._request_due(req, now):
                req["状态"] = "已过期"
                req["过期时间"] = format_time(now)
                req["办理位置"] = (
                    f"接单通知 {req.get('请求id')} 发给坐席「{req.get('坐席姓名')}」后"
                    f"超过 {req.get('超时秒数')} 秒未确认，请求已过期，暂留名额已释放，可重新领取。"
                )
                expired.append(req)
                self._append_event(
                    order, now, "确认请求过期",
                    f"{req.get('请求id')}（{req.get('渠道')}→{req.get('坐席姓名')}）超时未确认，释放 1 个暂留名额",
                    请求id=req.get("请求id"), 坐席=req.get("坐席姓名"),
                )
        if expired and order.get("当前请求id") in {r.get("请求id") for r in expired}:
            order["当前请求id"] = None
            order["预留坐席"] = None
            order["预留坐席id"] = None
            order["预留名额"] = 0
            order["预留到期时间"] = None
            if order.get("status") == "通知中":
                order["status"] = "待转接"
                order["pending"] = True
        return expired

    def expire_due(self, *, order_ref: Any = None, request_id: str | None = None,
                   now: Any = None) -> dict[str, Any]:
        """扫描并过期所有（或指定办理单/请求的）超时确认请求。"""
        moment = self._now(now)
        expired_views: list[dict[str, Any]] = []
        with store.edit(MODULE):
            for order in store.rows(MODULE):
                if order_ref is not None and not self._ref_matches(order, order_ref):
                    continue
                for req in self._refresh_expiry(order, moment):
                    if request_id and req.get("请求id") != request_id:
                        continue
                    expired_views.append(self._reservation_view(order, req))
        return {"ok": True, "code": "EXPIRED_SWEEP", "count": len(expired_views), "expired": expired_views}

    def expire_request(self, order_ref: Any, request_id: str | None = None, *, now: Any = None) -> dict[str, Any]:
        """显式过期某张单的当前（或指定）确认请求，用于时间可控的验收。"""
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            target = None
            if request_id:
                target = next((r for r in order.get("确认请求", []) if r.get("请求id") == request_id), None)
                if target is None:
                    return self._result(False, "NOT_FOUND", f"确认请求 {request_id} 不存在", order=order)
            expired = []
            if target is not None:
                if target.get("状态") != "待确认":
                    return self._result(False, "INVALID_STATE",
                                        f"请求 {request_id} 当前状态为 {target.get('状态')}，无需过期", order=order, request=target)
                target["到期时间"] = format_time(moment)
                expired = self._refresh_expiry(order, moment)
            else:
                expired = self._refresh_expiry(order, moment)
            req = expired[-1] if expired else self._live_request(order, moment)
            return self._result(True, "EXPIRED", "确认请求已过期，暂留名额已释放",
                                order=order, request=req, expired=len(expired))

    def mark_opened(self, order_ref: Any, request_id: str | None = None, *, now: Any = None) -> dict[str, Any]:
        """记录接收坐席打开了接单通知（但尚未确认）。"""
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            req = self._pick_request(order, request_id)
            if req is None:
                return self._result(False, "NO_PENDING_REQUEST", "没有可标记打开的确认请求", order=order)
            req["已打开"] = True
            req["打开时间"] = format_time(moment)
            self._append_event(order, moment, "通知已打开",
                               f"接收坐席「{req.get('坐席姓名')}」打开了接单通知 {req.get('请求id')}，尚未回确认")
            return self._result(True, "OPENED", "已记录通知打开状态", order=order, request=req)

    def mark_delivery_fault(self, order_ref: Any, *, fault: str = "回包中断",
                            request_id: str | None = None, reason: str = "", now: Any = None) -> dict[str, Any]:
        """模拟发送方回包中断 / 接单失败等投递故障，便于重试与办理位置核验。"""
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            req = self._pick_request(order, request_id)
            if req is None:
                return self._result(False, "NO_PENDING_REQUEST", "没有可标记故障的确认请求", order=order)
            if fault in ("接单失败", "接收失败"):
                req["状态"] = "失败"
                req["回包状态"] = "接单失败"
                req["失败原因"] = reason or "接收坐席接单失败"
                req["办理位置"] = f"请求 {req.get('请求id')} 接单失败：{req['失败原因']}；受理单仍在，可重试续办"
                if order.get("当前请求id") == req.get("请求id"):
                    order["当前请求id"] = None
                    order["预留坐席"] = None
                    order["预留坐席id"] = None
                    order["预留名额"] = 0
                    order["预留到期时间"] = None
                    if order.get("status") == "通知中":
                        order["status"] = "待转接"
                self._append_event(order, moment, "接单失败", f"{req.get('请求id')}：{req['失败原因']}")
            else:
                req["回包状态"] = "回包中断"
                req["失败原因"] = reason or "发送方回包中断（服务端受理与暂留已落库）"
                self._append_event(order, moment, "回包中断",
                                   f"{req.get('请求id')} 响应回包中断；服务端办理位置可查，重试返回同一次受理")
            return self._result(True, "FAULT_RECORDED", f"已记录投递故障：{fault}", order=order, request=req)

    @staticmethod
    def _pick_request(order: dict[str, Any], request_id: str | None) -> dict[str, Any] | None:
        if request_id:
            return next((r for r in order.get("确认请求", []) if r.get("请求id") == request_id), None)
        current_id = order.get("当前请求id")
        if current_id:
            req = next((r for r in order.get("确认请求", []) if r.get("请求id") == current_id), None)
            if req is not None:
                return req
        return order.get("确认请求", [])[-1] if order.get("确认请求") else None

    # ------------------------------------------------------------------ #
    # 调度：自动席位恢复 / 主管人工调度 / 重试 / 重新领取
    # ------------------------------------------------------------------ #
    @staticmethod
    def _result(ok: bool, code: str, message: str, *, order: dict[str, Any] | None = None,
                request: dict[str, Any] | None = None, capacity: dict[str, Any] | None = None,
                duplicated: bool = False, **extra: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": ok, "code": code, "message": message,
            "order": order, "request": request, "capacity": capacity,
            "duplicated": duplicated,
        }
        payload.update(extra)
        return payload

    def _dispatch_locked(self, order: dict[str, Any], now: datetime, *,
                         agent_ref: Any = None, channel: str = "自动匹配",
                         channel_key: str = "auto", operator: str = "",
                         ttl_seconds: int | None = None,
                         idempotency_key: str | None = None) -> dict[str, Any]:
        """在已打开的 pending_transfer 事务内执行调度（调用方负责事务）。"""
        if order.get("status") == "已取消":
            return self._result(False, "CANCELLED", "办理单已取消，不能发出转接", order=order)
        if order.get("status") == "已接手":
            req = self._pick_request(order, None)
            return self._result(False, "ALREADY_TAKEN",
                                f"办理单已由坐席「{order.get('接手坐席')}」确认接手，无需重复转接",
                                order=order, request=req, duplicated=True)

        self._refresh_expiry(order, now)

        # 幂等键命中同一请求：直接返回同一次受理的同一请求。
        if idempotency_key:
            hit = next((r for r in order.get("确认请求", []) if r.get("幂等键") == idempotency_key), None)
            if hit is not None:
                return self._result(True, "SAME_ACCEPTANCE",
                                    f"幂等键 {idempotency_key} 已受理，返回同一次确认请求 {hit.get('请求id')}",
                                    order=order, request=hit, duplicated=True,
                                    capacity=self._capacity_for(
                                        self._agent_by_ref(hit.get("坐席id")) or {}, now) if hit.get("坐席id") else None)

        # 关键去重：已有生效中的确认请求时，自动恢复 / 人工调度 / 重试最多生效一个，
        # 不新建请求、不重复暂留同一席位容量。
        live = self._live_request(order, now)
        if live is not None:
            capacity = self._capacity_for(self._agent_by_ref(live.get("坐席id")) or {}, now)
            self._append_event(
                order, now, f"{channel}（去重合并）",
                f"已有生效中的{live.get('渠道')}请求 {live.get('请求id')}→坐席「{live.get('坐席姓名')}」"
                f"（状态 {live.get('状态')}），本次{channel}不重复生效、不重复占额",
                请求id=live.get("请求id"), 本次渠道=channel,
            )
            return self._result(
                True, "DUPLICATE_ACTIVE",
                f"同一次受理已有待确认的接单通知 {live.get('请求id')}（{live.get('渠道')}→"
                f"「{live.get('坐席姓名')}」），自动席位恢复与人工调度最多生效一个，已返回原请求",
                order=order, request=live, capacity=capacity, duplicated=True,
                effective_channel=live.get("渠道"),
            )

        # 选择目标坐席
        if agent_ref is not None and str(agent_ref).strip() != "":
            agent = self._agent_by_ref(agent_ref)
            if agent is None:
                return self._result(False, "AGENT_NOT_FOUND", f"坐席 {agent_ref} 不存在", order=order)
            eligible, reason = self.agent_eligibility(agent, order)
            if not eligible:
                # 显式指定但不符合主题/技能/在线状态：直接拒绝，绝不改占别组名额。
                self._append_event(order, now, "调度被拒绝", f"{channel} 指定坐席不可接手：{reason}")
                return self._result(False, "AGENT_NOT_ELIGIBLE", reason, order=order,
                                    target_agent={"id": agent.get("id"), "坐席姓名": agent.get("坐席姓名"),
                                                  "技能组": agent.get("技能组"), "在线状态": agent.get("在线状态")})
            capacity = self._capacity_for(agent, now)
        else:
            agent, capacity, reason = self.choose_candidate(order, now)
            if agent is None:
                self._append_event(order, now, "调度无可用席位", reason)
                return self._result(False, "NO_AVAILABLE_AGENT", reason, order=order,
                                    match={"原主题": order.get("原主题"), "所需技能": order.get("所需技能")})

        if capacity["剩余名额"] < RESERVED_SLOTS_PER_REQUEST:
            blockers = "；".join(
                f"{d.get('咨询编号') or d['受理编号']}（{d['受理编号']}/{d['请求id']}）暂留 {d['占用名额']} 个"
                for d in capacity["暂留明细"]
            ) or "在办咨询已占满"
            message = (
                f"坐席「{capacity['坐席姓名']}」名额不足：上限 {capacity['服务上限']}，"
                f"已归属在办咨询 {capacity['在办咨询数']} 个，未完成转接暂留 {capacity['预留名额']} 个"
                f"（{blockers}），剩余 {capacity['剩余名额']} 个；本次转接不占用该席位"
            )
            self._append_event(order, now, "容量冲突", message,
                               坐席=capacity["坐席姓名"], 剩余名额=capacity["剩余名额"])
            return self._result(False, "CAPACITY_CONFLICT", message, order=order, capacity=capacity)

        # 落库新的确认请求 + 暂留指针（同一事务，容量检查与占用原子完成）
        seq = len(order.get("确认请求", [])) + 1
        request_id = f"CR-{int(order.get('id', 0)):04d}-{seq:02d}"
        ttl = int(ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds)
        moment = now
        request = {
            "请求id": request_id,
            "受理编号": order.get("受理编号"),
            "咨询编号": order.get("咨询编号", ""),
            "主题": order.get("原主题"),
            "所需技能": order.get("所需技能"),
            "渠道": channel,
            "调度方式": channel_key,
            "调度人": operator or ("系统" if channel_key == "auto_recovery" else "值班员"),
            "坐席id": agent.get("id"),
            "坐席姓名": agent.get("坐席姓名"),
            "技能组": agent.get("技能组", ""),
            "状态": "待确认",
            "幂等键": idempotency_key or f"{order.get('受理编号')}:{request_id}",
            "尝试序号": seq,
            "发出时间": format_time(moment),
            "确认时间": None,
            "打开时间": None,
            "过期时间": None,
            "到期时间": format_time(moment + timedelta(seconds=ttl)),
            "超时秒数": ttl,
            "回包状态": "已送达",
            "已打开": False,
            "失败原因": "",
            "占用名额": RESERVED_SLOTS_PER_REQUEST,
            "办理位置": (
                f"接单通知 {request_id} 已通过「{channel}」发给坐席「{agent.get('坐席姓名')}」"
                f"（技能组 {agent.get('技能组', '')}），暂留 1 个名额，等待接收坐席实际确认；"
                f"确认截止 {format_time(moment + timedelta(seconds=ttl))}"
            ),
        }
        order.setdefault("确认请求", []).append(request)
        order["当前请求id"] = request_id
        order["预留坐席"] = agent.get("坐席姓名")
        order["预留坐席id"] = agent.get("id")
        order["预留名额"] = RESERVED_SLOTS_PER_REQUEST
        order["预留到期时间"] = request["到期时间"]
        order["status"] = "通知中"
        order["pending"] = True
        order["abnormal"] = False
        self._append_event(
            order, moment, f"发出{channel}接单通知",
            f"{request_id} → 坐席「{agent.get('坐席姓名')}」，暂留名额 1，到期 {request['到期时间']}",
            请求id=request_id, 坐席=agent.get("坐席姓名"), 调度方式=channel_key,
        )
        new_capacity = self._capacity_for(agent, now)
        return self._result(True, "DISPATCHED",
                            f"已发出{channel}接单通知 {request_id}，坐席「{agent.get('坐席姓名')}」暂留 1 个名额",
                            order=order, request=request, capacity=new_capacity, duplicated=False)

    def dispatch(self, order_ref: Any, *, agent_ref: Any = None, channel: str = "工作台转接",
                 channel_key: str = "dispatch", operator: str = "",
                 ttl_seconds: int | None = None, idempotency_key: str | None = None,
                 now: Any = None) -> dict[str, Any]:
        """发出转接 / 接单通知（自动或人工的统一入口）。"""
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            return self._dispatch_locked(
                order, moment, agent_ref=agent_ref, channel=channel, channel_key=channel_key,
                operator=operator, ttl_seconds=ttl_seconds, idempotency_key=idempotency_key,
            )

    def auto_dispatch(self, order_ref: Any, *, ttl_seconds: int | None = None,
                      idempotency_key: str | None = None, now: Any = None) -> dict[str, Any]:
        """自动席位恢复触发：在符合主题+技能的在线坐席中自动选席发通知。"""
        return self.dispatch(order_ref, channel="自动席位恢复", channel_key="auto_recovery",
                             operator="系统", ttl_seconds=ttl_seconds,
                             idempotency_key=idempotency_key, now=now)

    def manual_dispatch(self, order_ref: Any, *, agent_ref: Any = None, operator: str = "主管",
                        ttl_seconds: int | None = None, idempotency_key: str | None = None,
                        now: Any = None) -> dict[str, Any]:
        """主管提交人工调度；若自动恢复已先生效则合并到同一次受理。"""
        return self.dispatch(order_ref, agent_ref=agent_ref, channel="主管人工调度",
                             channel_key="manual", operator=operator or "主管",
                             ttl_seconds=ttl_seconds, idempotency_key=idempotency_key, now=now)

    def retry(self, order_ref: Any, *, idempotency_key: str | None = None, now: Any = None) -> dict[str, Any]:
        """重试待转接：只返回同一次受理与实际办理位置，绝不重复占额。

        - 已有生效请求（含回包中断但服务端已受理）：原样返回该请求；
        - 上一请求失败/过期且名额已释放：在同一办理单上续发新请求，受理编号不变。
        """
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            self._refresh_expiry(order, moment)
            live = self._live_request(order, moment)
            if live is not None:
                self._append_event(order, moment, "重试待转接",
                                   f"重试只返回同一次受理 {order.get('受理编号')}，"
                                   f"当前请求 {live.get('请求id')} 状态 {live.get('状态')}，"
                                   f"办理位置：{live.get('办理位置')}",
                                   请求id=live.get("请求id"),)
                agent = self._agent_by_ref(live.get("坐席id"))
                return self._result(True, "SAME_ACCEPTANCE",
                                    f"重试未产生新受理：{order.get('受理编号')} 仍在请求 {live.get('请求id')}"
                                    f"（{live.get('渠道')}→「{live.get('坐席姓名')}」，{live.get('状态')}）",
                                    order=order, request=live,
                                    capacity=self._capacity_for(agent or {}, moment) if agent else None,
                                    duplicated=True, location=self._location_text(order, live))
            last = order.get("确认请求", [])[-1] if order.get("确认请求") else None
            target = None
            channel = "重试续办"
            if last is not None and last.get("状态") in ("失败", "已拒绝", "已过期"):
                target = last.get("坐席id") or last.get("坐席姓名")
                channel = f"重试续办（上次{last.get('状态')}）"
            result = self._dispatch_locked(
                order, moment, agent_ref=target, channel=channel, channel_key="retry",
                operator="发送方重试", idempotency_key=idempotency_key,
            )
            if result.get("ok") and result.get("request"):
                result["code"] = "REISSUED_SAME_ACCEPTANCE"
                result["message"] = f"同一次受理 {order.get('受理编号')} 续发确认请求 {result['request']['请求id']}"
                result["location"] = self._location_text(order, result["request"])
            return result

    def reclaim(self, order_ref: Any, *, agent_ref: Any = None, operator: str = "值班员",
                ttl_seconds: int | None = None, now: Any = None) -> dict[str, Any]:
        """过期后重新领取：确认暂留名额已释放，再实际发出转接。"""
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            expired = self._refresh_expiry(order, moment)
            live = self._live_request(order, moment)
            if live is not None:
                return self._result(False, "STILL_RESERVED",
                                    f"上次确认请求 {live.get('请求id')} 尚未过期，暂留名额仍有效，不能重复领取",
                                    order=order, request=live, duplicated=True)
            last = order.get("确认请求", [])[-1] if order.get("确认请求") else None
            if last is not None and last.get("状态") != "已过期":
                return self._result(False, "NOT_EXPIRED",
                                    f"上次请求 {last.get('请求id')} 状态为「{last.get('状态')}」，"
                                    f"仅在确认请求过期释放后才能重新领取",
                                    order=order, request=last)
            target = agent_ref if agent_ref is not None and str(agent_ref).strip() else (
                last.get("坐席id") or last.get("坐席姓名") if last else None
            )
            if expired:
                self._append_event(order, moment, "过期后重新领取",
                                    f"已确认旧请求过期释放，按值班调度重新领取并转接")
            return self._dispatch_locked(
                order, moment, agent_ref=target, channel="过期重新领取", channel_key="reclaim",
                operator=operator or "值班员", ttl_seconds=ttl_seconds,
            )

    def cancel(self, order_ref: Any, *, reason: str = "", now: Any = None) -> dict[str, Any]:
        """取消办理单：释放其全部待确认暂留。"""
        moment = self._now(now)
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            self._refresh_expiry(order, moment)
            for req in order.get("确认请求", []):
                if req.get("状态") == "待确认":
                    req["状态"] = "已拒绝"
                    req["办理位置"] = f"办理单取消，请求 {req.get('请求id')} 作废，名额释放"
            order["status"] = "已取消"
            order["pending"] = False
            order["abnormal"] = True
            order["当前请求id"] = None
            order["预留坐席"] = None
            order["预留坐席id"] = None
            order["预留名额"] = 0
            order["预留到期时间"] = None
            self._append_event(order, moment, "取消办理", reason or "客服取消待转接办理单")
            return self._result(True, "CANCELLED", "办理单已取消，暂留名额已释放", order=order)

    # ------------------------------------------------------------------ #
    # 接收坐席实际确认接手
    # ------------------------------------------------------------------ #
    def confirm(self, order_ref: Any, *, request_id: str | None = None,
                agent_ref: Any = None, confirm_by: str | None = None,
                now: Any = None) -> dict[str, Any]:
        """接收坐席实际确认接手；只有被通知的坐席本人可以确认。"""
        moment = self._now(now)
        attribution: dict[str, Any] | None = None
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            self._refresh_expiry(order, moment)
            req = self._pick_request(order, request_id)
            if req is None or req.get("状态") != "待确认":
                return self._result(False, "NO_PENDING_REQUEST",
                                    "没有待确认的接单通知，不能确认接手（可先发起转接或重新领取）",
                                    order=order, request=req)
            if self._request_due(req, moment):
                self._refresh_expiry(order, moment)
                return self._result(False, "EXPIRED",
                                    f"确认请求 {req.get('请求id')} 已过期，暂留名额已释放，请重新领取后再转接",
                                    order=order, request=req)

            # 接收坐席身份核验
            expected_name = str(req.get("坐席姓名") or "").strip()
            if agent_ref is not None or confirm_by is not None:
                checker = self._agent_by_ref(agent_ref) if agent_ref is not None else self._find_agent_by_name(confirm_by)
                actual_name = str(checker.get("坐席姓名") if checker else (agent_ref or confirm_by)).strip()
                if actual_name != expected_name:
                    self._append_event(order, moment, "确认被拒绝",
                                       f"「{actual_name}」尝试确认属于「{expected_name}」的请求 {req.get('请求id')}")
                    return self._result(False, "AGENT_MISMATCH",
                                        f"只有接单通知的接收坐席「{expected_name}」可以确认接手，「{actual_name}」无权确认",
                                        order=order, request=req)

            req["状态"] = "已确认"
            req["确认时间"] = format_time(moment)
            req["回包状态"] = "已送达"
            req["办理位置"] = (
                f"接收坐席「{expected_name}」已于 {format_time(moment)} 实际确认接手"
                f"（请求 {req.get('请求id')}），办理单归属该坐席，原主题与派单记录保留。"
            )
            order["status"] = "已接手"
            order["pending"] = False
            order["abnormal"] = False
            order["接手坐席"] = expected_name
            order["接手时间"] = format_time(moment)
            order["当前请求id"] = req.get("请求id")
            # 已确认后不再是「暂留」：容量改由咨询登记的在办归属结算。
            order["预留名额"] = 0
            order["预留到期时间"] = None
            self._append_event(order, moment, "确认接手",
                               f"接收坐席「{expected_name}」实际确认，办理单 {order.get('受理编号')} 完成转接",
                               请求id=req.get("请求id"), 坐席=expected_name)
            attribution = {
                "order_code": order.get("受理编号"),
                "inquiry_id": order.get("来源咨询id"),
                "inquiry_ref": order.get("咨询编号"),
                "content": order.get("咨询内容"),
                "agent_name": expected_name,
                "time": format_time(moment),
            }
            capacity = self._capacity_for(self._agent_by_ref(req.get("坐席id")) or {}, moment)
            result = self._result(True, "CONFIRMED",
                                  f"坐席「{expected_name}」已确认接手 {order.get('受理编号')}",
                                  order=order, request=req, capacity=capacity)

        # 跨模块回写放在事务外：把来源咨询归属给接手坐席（工作量仍以咨询登记为准）。
        if attribution is not None:
            self._attribute_inquiry(attribution)
            result["capacity"] = self.agent_capacity(expected_name, now=moment)
        return result

    def _match_inquiry(self, rows: list[dict[str, Any]], spec: dict[str, Any]) -> dict[str, Any] | None:
        if spec.get("inquiry_id") not in (None, ""):
            try:
                hit = next((q for q in rows if int(q.get("id", -1)) == int(spec["inquiry_id"])), None)
                if hit:
                    return hit
            except (TypeError, ValueError):
                pass
        ref = str(spec.get("inquiry_ref") or "").strip()
        if ref:
            hit = next((q for q in rows if ref in {
                str(q.get("登记编号", "")), str(q.get("用户编号", "")), str(q.get("咨询编号", "")),
                str(q.get("id", "")),
            }), None)
            if hit:
                return hit
        content = str(spec.get("content") or "").strip()
        if content:
            hit = next((q for q in rows if str(q.get("咨询内容", "")).strip() == content), None)
            if hit:
                return hit
        return None

    def _attribute_inquiry(self, spec: dict[str, Any]) -> dict[str, Any] | None:
        """确认接手后把来源咨询登记归属给接收坐席，并确保处于在办状态。"""
        with store.edit("inquiry"):
            rows = store.rows("inquiry")
            inquiry = self._match_inquiry(rows, spec)
            if inquiry is None:
                return None
            inquiry["负责人"] = spec["agent_name"]
            if inquiry.get("status") in ("草稿", None, ""):
                inquiry["status"] = "已确认"
                inquiry["pending"] = False
            note = f"待转接办理单 {spec['order_code']} 经接收坐席 {spec['agent_name']} 确认接手（{spec['time']}）"
            old_note = str(inquiry.get("备注说明") or "")
            if spec["order_code"] not in old_note:
                inquiry["备注说明"] = (old_note + " | " + note).strip(" |")
            return inquiry

    # ------------------------------------------------------------------ #
    # 改判留痕（不抹掉原份派单）
    # ------------------------------------------------------------------ #
    def readjudicate(self, order_ref: Any, *, new_topic: str | None = None,
                     review_label: str | None = None, reviewer: str = "",
                     reason: str = "", review_id: Any = None, now: Any = None) -> dict[str, Any]:
        """下一次改判：追加改判记录；原主题快照与全部派单/确认请求保持不动。"""
        moment = self._now(now)
        new_topic = str(new_topic or review_label or "").strip()
        if not new_topic:
            return self._result(False, "VALIDATION", "改判后的主题不能为空")
        with store.edit(MODULE):
            order = self._find_order_row(order_ref)
            if order is None:
                return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
            record = {
                "改判时间": format_time(moment),
                "原主题": order.get("原主题"),
                "改判后主题": new_topic,
                "改判人": reviewer or "",
                "改判原因": reason or "",
                "关联复核id": review_id,
            }
            order.setdefault("改判记录", []).append(record)
            order["当前主题"] = new_topic
            self._append_event(
                order, moment, "意图改判",
                f"主题由「{order.get('原主题')}」改判为「{new_topic}」；原主题快照、原份派单与"
                f"{len(order.get('确认请求', []))} 条确认请求全部保留",
                改判后主题=new_topic,
            )
            return self._result(True, "READJUDICATED",
                               f"已记录改判：「{order.get('原主题')}」→「{new_topic}」，原份派单未被抹掉",
                               order=order)

    # ------------------------------------------------------------------ #
    # 查询：转接记录、实际办理位置
    # ------------------------------------------------------------------ #
    def _location_text(self, order: dict[str, Any], req: dict[str, Any] | None) -> str:
        if order.get("status") == "已接手":
            return f"办理单 {order.get('受理编号')} 已由坐席「{order.get('接手坐席')}」于 {order.get('接手时间')} 确认接手，办理完成"
        if order.get("status") == "已取消":
            return f"办理单 {order.get('受理编号')} 已取消"
        live = req or self._live_request(order, self._clock())
        if live is not None:
            return live.get("办理位置", "")
        last = order.get("确认请求", [])[-1] if order.get("确认请求") else None
        if last is not None and last.get("状态") == "已过期":
            return f"上次接单通知 {last.get('请求id')} 已过期、名额已释放，可重新领取实际转接"
        return f"办理单 {order.get('受理编号')} 已保留（原主题「{order.get('原主题')}」），等待匹配主题与技能的可用坐席"

    def locate(self, order_ref: Any, *, now: Any = None) -> dict[str, Any]:
        """查出办理单当前的实际办理位置（回包中断/失败重试后使用）。只读查询不改库。"""
        moment = self._now(now)
        order = self._find_order_row(order_ref)
        if order is None:
            return self._result(False, "NOT_FOUND", f"待转接办理单 {order_ref} 不存在")
        live = self._live_request(order, moment)
        agent = self._agent_by_ref(live.get("坐席id")) if live else (
            self._find_agent_by_name(order.get("接手坐席")) if order.get("接手坐席") else None
        )
        capacity = self._capacity_for(agent, moment) if agent else None
        return self._result(
            True, "LOCATION", self._location_text(order, live),
            order=order, request=live or (order.get("确认请求", [])[-1] if order.get("确认请求") else None),
            capacity=capacity,
            location=self._location_text(order, live),
        )

    def order_capacity(self, order_ref: Any, *, now: Any = None) -> dict[str, Any] | None:
        """从转接列表重开某张单后查看：上次确认请求状态 + 实际已占用余量。"""
        moment = self._now(now)
        order = self._find_order_row(order_ref)
        if order is None:
            return None
        req = self._live_request(order, moment) or self._pick_request(order, None)
        agent_ref = (req or {}).get("坐席id") or (req or {}).get("坐席姓名") or order.get("预留坐席id") or order.get("接手坐席")
        capacity = self.agent_capacity(agent_ref, now=moment) if agent_ref else None
        return {
            "受理编号": order.get("受理编号"),
            "咨询编号": order.get("咨询编号"),
            "原主题": order.get("原主题"),
            "order_status": order.get("status"),
            "last_request": req,
            "last_request_status": (req or {}).get("状态"),
            "location": self._location_text(order, req),
            "capacity": capacity,
        }

    def list_orders(self, *, status: str | None = None, topic: str | None = None,
                    skill: str | None = None, ref: str | None = None, agent: str | None = None,
                    keyword: str | None = None, page: int = 1, size: int = 20) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(MODULE))
        if status:
            rows = [o for o in rows if o.get("status") == status]
        if topic:
            rows = [o for o in rows if topic.casefold() in str(o.get("原主题", "")).casefold()]
        if skill:
            rows = [o for o in rows if skill.casefold() in str(o.get("所需技能", "")).casefold()]
        if ref:
            rows = [o for o in rows if self._ref_matches(o, ref)]
        if agent:
            rows = [
                o for o in rows
                if agent in str(o.get("接手坐席", ""))
                or any(agent in str(r.get("坐席姓名", "")) for r in o.get("确认请求", []))
            ]
        if keyword:
            haystacks = [
                f"{o.get('受理编号','')} {o.get('咨询编号','')} {o.get('原主题','')} "
                f"{o.get('所需技能','')} {o.get('等候来历','')} {o.get('创建人','')}"
            ]
            rows = [o for o, hay in zip(rows, haystacks) if keyword.casefold() in hay.casefold()]
        rows.sort(key=lambda o: int(o.get("id", 0)), reverse=True)
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def list_transferred(self, *, keyword: str | None = None, page: int = 1,
                         size: int = 50) -> tuple[list[dict[str, Any]], int]:
        """已转接记录：仍可查到原主题与等候来历（含改判后保留的原份派单）。"""
        rows = [
            o for o in store.rows(MODULE)
            if o.get("status") == "已接手"
            or any(r.get("状态") == "已确认" for r in o.get("确认请求", []))
        ]
        view = [
            {
                "id": o.get("id"),
                "受理编号": o.get("受理编号"),
                "登记编号": o.get("登记编号"),
                "咨询编号": o.get("咨询编号"),
                "原主题": o.get("原主题"),
                "所需技能": o.get("所需技能"),
                "等候来历": o.get("等候来历"),
                "创建人": o.get("创建人"),
                "创建时间": o.get("创建时间"),
                "接手坐席": o.get("接手坐席"),
                "接手时间": o.get("接手时间"),
                "status": o.get("status"),
                "最近请求": (o.get("确认请求") or [None])[-1],
                "改判次数": len(o.get("改判记录", [])),
            }
            for o in rows
        ]
        if keyword:
            view = [v for v in view if keyword.casefold() in
                    f"{v['受理编号']} {v['咨询编号']} {v['原主题']} {v['等候来历']}".casefold()]
        total = len(view)
        start = (page - 1) * size
        return view[start:start + size], total

    # ------------------------------------------------------------------ #
    # 坐席上线钩子：离线 -> 在线时自动发出匹配办理单的接单通知
    # ------------------------------------------------------------------ #
    def set_agent_status(self, agent_ref: Any, status: str, *, now: Any = None) -> dict[str, Any]:
        """更新坐席在线状态；变为「在线」时触发匹配待转接单的自动接单通知。"""
        moment = self._now(now)
        valid = ("在线", "离线", "忙碌", "休息")
        if status not in valid:
            return self._result(False, "VALIDATION", f"在线状态需为: {', '.join(valid)}")
        with store.edit("agent"):
            agent = self._agent_by_ref(agent_ref)
            if agent is None:
                return self._result(False, "AGENT_NOT_FOUND", f"坐席 {agent_ref} 不存在")
            previous = str(agent.get("在线状态", ""))
            agent["在线状态"] = status
            agent["pending"] = False
            if agent.get("status") in ("草稿",):
                agent["status"] = "已确认"
        triggered = []
        if previous != "在线" and status == "在线":
            triggered = self.on_agent_online(agent.get("id"), now=moment)
        return self._result(True, "AGENT_STATUS_UPDATED",
                            f"坐席「{agent.get('坐席姓名')}」状态 {previous or '未知'} → {status}",
                            **{"agent": agent, "online_dispatches": triggered.get("dispatched", [])})

    def on_agent_online(self, agent_ref: Any, *, now: Any = None) -> dict[str, Any]:
        """匹配主题的坐席从离线回到在线：为所有匹配且有名额的待转接单发 Q6 式通知。"""
        moment = self._now(now)
        agent = self._agent_by_ref(agent_ref)
        if agent is None:
            return self._result(False, "AGENT_NOT_FOUND", f"坐席 {agent_ref} 不存在")
        # 先把离线 -> 在线的状态落库，再重新读取快照，保证匹配用的是最新在线状态。
        with store.edit("agent"):
            current = self._agent_by_ref(agent_ref)
            if current is not None:
                current["在线状态"] = "在线"
                if current.get("status") == "草稿":
                    current["status"] = "已确认"
        agent = self._agent_by_ref(agent_ref)
        dispatched: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for order in list(store.rows(MODULE)):
            if order.get("status") not in ("待转接", "通知中"):
                continue
            ok, reason = self.agent_eligibility(agent, order)
            if not ok:
                skipped.append({"受理编号": order.get("受理编号"), "咨询编号": order.get("咨询编号"),
                                "ok": False, "message": reason})
                continue
            result = self.dispatch(order.get("id"), agent_ref=agent.get("id"),
                                   channel="自动席位恢复", channel_key="auto_recovery",
                                   operator="系统", now=moment)
            if result.get("ok") and not result.get("duplicated"):
                dispatched.append({
                    "受理编号": order.get("受理编号"), "咨询编号": order.get("咨询编号"),
                    "请求id": result["request"]["请求id"], "坐席": agent.get("坐席姓名"),
                    "capacity": result.get("capacity"),
                })
            else:
                skipped.append({
                    "受理编号": order.get("受理编号"), "咨询编号": order.get("咨询编号"),
                    "ok": result.get("ok", False), "code": result.get("code"),
                    "message": result.get("message"),
                })
        return self._result(True, "AGENT_ONLINE_TRIGGERED",
                            f"坐席「{agent.get('坐席姓名')}」上线，触发 {len(dispatched)} 张待转接单的接单通知",
                            agent={"id": agent.get("id"), "坐席姓名": agent.get("坐席姓名"),
                                   "技能组": agent.get("技能组")},
                            dispatched=dispatched, skipped=skipped)

    # ------------------------------------------------------------------ #
    # 通用资源动作入口（供 /api/pending_transfer/{id}/actions 与工作台复用）
    # ------------------------------------------------------------------ #
    def run_action(self, entry_id: int, action: str, remark: str | None = None):  # type: ignore[override]
        order = store.find(MODULE, entry_id)
        if order is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        ref = order.get("受理编号") or entry_id

        def _finish(result: dict[str, Any]):
            # 对齐通用动作契约：业务拒绝时 entry=None，路由层据此返回 ok=false。
            if result.get("ok"):
                return result.get("order") or store.find(MODULE, entry_id), result.get("message", "")
            return None, result.get("message", "动作未执行")

        if action == "保留办理":
            if order.get("status") == "已取消":
                return None, "办理单已取消，不能保留"
            with store.edit(MODULE):
                fresh = store.find(MODULE, entry_id)
                fresh["status"] = "待转接"
                fresh["pending"] = True
            return store.find(MODULE, entry_id), f"{self.ENTITY}已保留办理，等待匹配坐席"

        if action in ("发出接单通知",):
            return _finish(self.dispatch(ref, channel="工作台发出接单通知"))

        if action == "自动席位恢复":
            return _finish(self.auto_dispatch(ref))

        if action == "主管人工调度":
            return _finish(self.manual_dispatch(ref, operator="主管"))

        if action == "重试转接":
            return _finish(self.retry(ref))

        if action == "确认接手":
            return _finish(self.confirm(ref))

        if action == "过期释放":
            result = self.expire_due(order_ref=ref)
            return store.find(MODULE, entry_id), f"已过期释放 {result['count']} 条确认请求"

        if action == "重新领取":
            return _finish(self.reclaim(ref))

        if action == "取消办理":
            return _finish(self.cancel(ref, reason=remark or ""))

        return None, f"动作「{action}」不属于{MODULE}可执行范围"

    # ------------------------------------------------------------------ #
    # 直观别名：便于不同调用方按业务语言直接使用
    # ------------------------------------------------------------------ #
    def create_pending_transfer(self, values: dict[str, Any], **kwargs: Any):
        """登记待转接办理单（= create_order）。"""
        return self.create_order(values, **kwargs)

    def hold(self, values: dict[str, Any], **kwargs: Any):
        """客服选中已确认主题后先保留办理。"""
        return self.create_order(values, **kwargs)

    def list_pending_transfers(self, **kwargs: Any):
        return self.list_orders(**kwargs)

    def get_pending_transfer(self, ref: Any):
        return self.get_order(ref)

    def list_transfer_records(self, **kwargs: Any):
        return self.list_transferred(**kwargs)

    def send_notification(self, order_ref: Any, **kwargs: Any):
        """发出接单通知（统一调度入口）。"""
        return self.dispatch(order_ref, **kwargs)

    def issue_notice(self, order_ref: Any, **kwargs: Any):
        return self.dispatch(order_ref, **kwargs)

    def retry_transfer(self, order_ref: Any, **kwargs: Any):
        return self.retry(order_ref, **kwargs)

    def confirm_takeover(self, order_ref: Any, **kwargs: Any):
        """接收坐席实际确认接手（= confirm）。"""
        return self.confirm(order_ref, **kwargs)

    def accept_transfer(self, order_ref: Any, **kwargs: Any):
        return self.confirm(order_ref, **kwargs)

    def reclaim_slot(self, order_ref: Any, **kwargs: Any):
        """过期后重新领取名额并转接（= reclaim）。"""
        return self.reclaim(order_ref, **kwargs)

    def sweep_expired(self, **kwargs: Any):
        return self.expire_due(**kwargs)

    def get_location(self, order_ref: Any, **kwargs: Any):
        return self.locate(order_ref, **kwargs)

    def track(self, order_ref: Any, **kwargs: Any):
        return self.locate(order_ref, **kwargs)

    def capacity_for_agent(self, agent_ref: Any, **kwargs: Any):
        return self.agent_capacity(agent_ref, **kwargs)

    def handle_agent_online(self, agent_ref: Any, **kwargs: Any):
        return self.on_agent_online(agent_ref, **kwargs)

    def agent_came_online(self, agent_ref: Any, **kwargs: Any):
        return self.on_agent_online(agent_ref, **kwargs)

    def manual_schedule(self, order_ref: Any, **kwargs: Any):
        """主管人工调度（= manual_dispatch）。"""
        return self.manual_dispatch(order_ref, **kwargs)

    def change_topic(self, order_ref: Any, **kwargs: Any):
        """改判并留痕（= readjudicate），原份派单保留。"""
        return self.readjudicate(order_ref, **kwargs)

    def re_adjudicate(self, order_ref: Any, **kwargs: Any):
        return self.readjudicate(order_ref, **kwargs)


# 模块级单例，供不经过注册表的调用方（脚本 / 测试 / 其他路由）直接复用。
pending_transfer_service = PendingTransferService()
