"""Q6/Q7 场景验收：待转接办理单的保留、通知、去重、容量冲突、确认、过期重领与改判留痕。

这些测试同时作为该特性的可执行规格：所有时间都通过可注入时钟 / 显式 now 推进，
不依赖真实睡眠。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

T0 = datetime(2026, 12, 4, 9, 0, 0, tzinfo=timezone.utc)
T_OPEN = T0 + timedelta(seconds=120)
T_EXPIRE = T0 + timedelta(seconds=301)
T_CONFIRM = T_EXPIRE + timedelta(seconds=30)


class Clock:
    def __init__(self, moment: datetime = T0):
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


@pytest.fixture
def pt_env(tmp_path, monkeypatch):
    """每个测试使用独立 sqlite，并清空已导入的 app 模块以便按新环境重建 store。"""
    db_path = tmp_path / "workbench-pt.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", str(db_path))
    monkeypatch.setenv("TRIAGE_DB", str(tmp_path / "triage.sqlite3"))
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    yield
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]


def seed(module: str, **fields):
    from app.store import store

    with store.edit(module):
        rows = store.rows(module)
        nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {"id": nid, "pending": False, "abnormal": False}
        entry.update(fields)
        rows.append(entry)
    return nid


def build_world():
    """搭建 Q6/Q7 世界：张三（技术支持，上限2，已有1条在办→仅剩1名额）、
    王五（售后服务，在线，不能跨组占用）、李四（技术支持，离线）。"""
    seed("category", 类别名称="播放体验", 关键词集="播放,视频,卡顿", 优先级="1",
         启用状态="已启用", status="已确认", 登记编号="CATE-Q6", 负责人="t",
         生效版本="v1", 备注说明="")
    zs_id = seed("agent", 坐席姓名="张三", 技能组="技术支持", 在线状态="离线",
                 服务上限="2", status="已确认", 登记编号="AGEN-ZS", 负责人="admin",
                 生效版本="v1", 备注说明="匹配播放主题的坐席")
    ww_id = seed("agent", 坐席姓名="王五", 技能组="售后服务", 在线状态="在线",
                 服务上限="10", status="已确认", 登记编号="AGEN-WW", 负责人="admin",
                 生效版本="v1", 备注说明="别组坐席")
    ls_id = seed("agent", 坐席姓名="李四", 技能组="技术支持", 在线状态="离线",
                 服务上限="10", status="已确认", 登记编号="AGEN-LS", 负责人="admin",
                 生效版本="v1", 备注说明="同组离线")
    # Q6/Q7 两条来源咨询，初始归属发送方客服；另有一条张三已在办的咨询占 1 个名额。
    seed("inquiry", 用户编号="UQ6", 咨询内容="Q6 视频播放时画面卡顿没有声音",
         咨询渠道="在线客服", 登记时间="2026-12-04 08:50", 登记编号="Q6",
         负责人="客服小美", 生效版本="v1", 备注说明="Q6 原咨询", status="待确认", pending=True)
    seed("inquiry", 用户编号="UQ7", 咨询内容="Q7 暂停后音频断断续续",
         咨询渠道="在线客服", 登记时间="2026-12-04 08:55", 登记编号="Q7",
         负责人="客服小美", 生效版本="v1", 备注说明="Q7 原咨询", status="待确认", pending=True)
    seed("inquiry", 用户编号="UL1", 咨询内容="张三正在处理的另一条播放问题",
         咨询渠道="在线客服", 登记时间="2026-12-04 07:00", 登记编号="INQU-LOAD-ZS",
         负责人="张三", 生效版本="v1", 备注说明="在办负载", status="已确认", pending=False)

    from app.services.pending_transfer import PendingTransferService

    clock = Clock()
    svc = PendingTransferService(clock=clock, default_ttl_seconds=300)
    return svc, clock, {"张三": zs_id, "王五": ww_id, "李四": ls_id}


def create_q6(svc):
    order, missing = svc.create_order({
        "咨询编号": "Q6",
        "咨询内容": "Q6 视频播放时画面卡顿没有声音",
        "原主题": "播放体验",
        "主题来源": "已确认意图预测",
        "所需技能": "技术支持",
        "创建人": "客服小美",
    })
    assert not missing
    return order


def create_q7(svc):
    order, missing = svc.create_order({
        "咨询编号": "Q7",
        "咨询内容": "Q7 暂停后音频断断续续",
        "原主题": "播放体验",
        "所需技能": "技术支持",
        "创建人": "值班员",
    })
    assert not missing
    return order


class TestPendingTransferQ6Q7:
    def test_hold_creates_durable_order_with_origin_and_explainable_empty(self, pt_env):
        svc, clock, ids = build_world()
        q6 = create_q6(svc)
        assert q6["受理编号"] == "PT-0001"
        assert svc.get_order("Q6")["id"] == q6["id"]
        assert q6["原主题"] == "播放体验"
        assert "播放体验" in q6["等候来历"] and "技术支持" in q6["等候来历"]
        # 张三/李四离线、王五不同组：自动匹配应给出可说明原因且不占别组名额。
        result = svc.auto_dispatch("Q6", now=T0)
        assert result["ok"] is False
        assert result["code"] == "NO_AVAILABLE_AGENT"
        assert "播放体验" in result["message"] and "技术支持" in result["message"]
        ww_cap = svc.agent_capacity(ids["王五"], now=T0)
        assert ww_cap["预留名额"] == 0 and ww_cap["剩余名额"] == 10
        assert svc.get_order("Q6")["确认请求"] == []

    def test_agent_online_emits_notification_and_reserves_last_slot(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        result = svc.on_agent_online(ids["张三"], now=T0)
        assert result["ok"] is True
        assert len(result["dispatched"]) == 1
        q6 = svc.get_order("Q6")
        assert q6["status"] == "通知中"
        assert len(q6["确认请求"]) == 1
        req = q6["确认请求"][0]
        assert req["渠道"] == "自动席位恢复"
        assert req["坐席姓名"] == "张三" and req["状态"] == "待确认"
        assert req["到期时间"] == (T0 + timedelta(seconds=300)).isoformat(timespec="seconds")
        cap = svc.agent_capacity(ids["张三"], now=T0)
        assert cap["服务上限"] == 2
        assert cap["在办咨询数"] == 1          # INQU-LOAD-ZS 已归属且在办
        assert cap["预留名额"] == 1           # Q6 暂留
        assert cap["已占用名额"] == 2
        assert cap["剩余名额"] == 0           # 只余的一个名额被 Q6 暂留
        assert cap["暂留明细"][0]["咨询编号"] == "Q6"
        # 别组在线坐席完全不受影响
        assert svc.agent_capacity(ids["王五"], now=T0)["预留名额"] == 0

    def test_retry_after_packet_interrupt_returns_same_acceptance(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        q6_before = svc.get_order("Q6")
        req_id = q6_before["当前请求id"]
        # 发送方回包中断：服务端受理与暂留已落库。
        fault = svc.mark_delivery_fault("Q6", fault="回包中断", now=T_OPEN)
        assert fault["request"]["回包状态"] == "回包中断"
        retry = svc.retry("Q6", now=T_OPEN)
        assert retry["ok"] is True
        assert retry["duplicated"] is True
        assert retry["request"]["请求id"] == req_id
        q6 = svc.get_order("Q6")
        assert len(q6["确认请求"]) == 1       # 不产生第二条请求
        assert q6["当前请求id"] == req_id
        cap = svc.agent_capacity(ids["张三"], now=T_OPEN)
        assert cap["预留名额"] == 1 and cap["剩余名额"] == 0
        location = svc.locate("Q6", now=T_OPEN)
        assert req_id in location["location"] and "张三" in location["location"]

    def test_manual_dispatch_converges_with_auto_at_most_one_effective(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        auto_req = svc.get_order("Q6")["确认请求"][0]["请求id"]
        # 接收坐席打开后迟迟未确认；主管提交 Q6 人工调度。
        svc.mark_opened("Q6", now=T_OPEN)
        manual = svc.manual_dispatch("Q6", agent_ref=ids["张三"], operator="主管周", now=T_OPEN)
        assert manual["ok"] is True
        assert manual["code"] == "DUPLICATE_ACTIVE"
        assert manual["duplicated"] is True
        assert manual["request"]["请求id"] == auto_req
        assert manual["effective_channel"] == "自动席位恢复"
        q6 = svc.get_order("Q6")
        assert len(q6["确认请求"]) == 1       # 自动 + 人工最多生效一个
        cap = svc.agent_capacity(ids["张三"], now=T_OPEN)
        assert cap["暂留转接数"] == 1 and cap["预留名额"] == 1
        # 人工调度事件已留痕，但没有第二次占额
        assert any("人工调度" in e["动作"] and "合并" in e["动作"] for e in q6["事件日志"])

    def test_q7_conflicts_with_q6_reservation_and_cannot_take_other_group_slots(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        create_q7(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        # 值班员把同技能 Q7 分给只余一个名额（现已被 Q6 暂留占满）的张三。
        q7 = svc.dispatch("Q7", agent_ref=ids["张三"], channel="值班员派单",
                          channel_key="duty", operator="值班员", now=T_OPEN)
        assert q7["ok"] is False
        assert q7["code"] == "CAPACITY_CONFLICT"
        assert "Q6" in q7["message"] and "名额不足" in q7["message"]
        assert q7["request"] is None
        q7_row = svc.get_order("Q7")
        assert q7_row["确认请求"] == [] and q7_row["status"] == "待转接"
        cap_zs = svc.agent_capacity(ids["张三"], now=T_OPEN)
        assert cap_zs["预留名额"] == 1 and cap_zs["剩余名额"] == 0
        # 不能改用别组（售后服务/王五）的名额。
        cross = svc.dispatch("Q7", agent_ref=ids["王五"], now=T_OPEN)
        assert cross["ok"] is False and cross["code"] == "AGENT_NOT_ELIGIBLE"
        assert "技能" in cross["message"]
        assert svc.agent_capacity(ids["王五"], now=T_OPEN)["预留名额"] == 0
        # 离线的同组李四也不能接手。
        offline = svc.dispatch("Q7", agent_ref=ids["李四"], now=T_OPEN)
        assert offline["ok"] is False and offline["code"] == "AGENT_NOT_ELIGIBLE"

    def test_reopen_q6_capacity_shows_last_request_status_and_occupied(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        view = svc.order_capacity("Q6", now=T_OPEN)
        assert view["order_status"] == "通知中"
        assert view["last_request_status"] == "待确认"
        assert view["last_request"]["请求id"] == svc.get_order("Q6")["当前请求id"]
        cap = view["capacity"]
        assert cap["坐席姓名"] == "张三"
        assert cap["已占用名额"] == 2 and cap["剩余名额"] == 0
        assert any(d["咨询编号"] == "Q6" and d["请求状态"] == "待确认" for d in cap["暂留明细"])
        assert "办理位置" in view["last_request"]

    def test_q6_expiry_releases_slot_and_q7_reclaim_can_transfer(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        create_q7(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        # Q6 长时间未确认 → 过期清扫，暂留释放。
        swept = svc.expire_due(now=T_EXPIRE)
        assert swept["count"] == 1
        q6 = svc.get_order("Q6")
        assert q6["确认请求"][0]["状态"] == "已过期"
        assert q6["status"] == "待转接" and q6["当前请求id"] is None
        cap_after_expiry = svc.agent_capacity(ids["张三"], now=T_EXPIRE)
        assert cap_after_expiry["预留名额"] == 0
        assert cap_after_expiry["在办咨询数"] == 1
        assert cap_after_expiry["剩余名额"] == 1
        # Q7 过期后重新领取（此时 Q7 还没有请求，等价于检查名额可用后实际转接）。
        reclaim = svc.reclaim("Q7", agent_ref=ids["张三"], operator="值班员", now=T_EXPIRE)
        assert reclaim["ok"] is True and reclaim["code"] == "DISPATCHED"
        q7_req = reclaim["request"]
        assert q7_req["坐席姓名"] == "张三" and q7_req["状态"] == "待确认"
        cap_held = svc.agent_capacity(ids["张三"], now=T_EXPIRE)
        assert cap_held["预留名额"] == 1 and cap_held["剩余名额"] == 0
        # 未过期时重复领取被拒。
        again = svc.reclaim("Q7", agent_ref=ids["张三"], now=T_EXPIRE + timedelta(seconds=10))
        assert again["ok"] is False and again["code"] == "STILL_RESERVED"
        # 接收坐席实际确认 Q7。
        confirm = svc.confirm("Q7", agent_ref=ids["张三"], now=T_CONFIRM)
        assert confirm["ok"] is True and confirm["code"] == "CONFIRMED"
        q7 = svc.get_order("Q7")
        assert q7["status"] == "已接手" and q7["接手坐席"] == "张三"
        assert q7["确认请求"][-1]["状态"] == "已确认"
        # Q7 来源咨询被归属到张三；工作量按咨询登记结算：LOAD-ZS + Q7 = 2，暂留归零。
        cap_done = svc.agent_capacity(ids["张三"], now=T_CONFIRM)
        assert cap_done["在办咨询数"] == 2
        assert {q["登记编号"] for q in cap_done["在办咨询"]} == {"INQU-LOAD-ZS", "Q7"}
        assert cap_done["预留名额"] == 0 and cap_done["已占用名额"] == 2 and cap_done["剩余名额"] == 0

    def test_q6_confirm_requires_recipient_and_settles_workload(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        # 非接收坐席不能确认。
        wrong = svc.confirm("Q6", agent_ref=ids["王五"], now=T_OPEN)
        assert wrong["ok"] is False and wrong["code"] == "AGENT_MISMATCH"
        assert svc.get_order("Q6")["确认请求"][0]["状态"] == "待确认"
        # 接收坐席张三实际确认。
        ok = svc.confirm("Q6", confirm_by="张三", now=T_OPEN)
        assert ok["ok"] is True
        q6 = svc.get_order("Q6")
        assert q6["status"] == "已接手" and q6["接手时间"]
        # 来源咨询 Q6 归属张三并在办。
        from app.store import store

        q6_inq = next(q for q in store.rows("inquiry") if q.get("登记编号") == "Q6")
        assert q6_inq["负责人"] == "张三" and q6_inq["status"] == "待确认"
        cap = svc.agent_capacity(ids["张三"], now=T_OPEN)
        assert cap["在办咨询数"] == 2  # LOAD-ZS + Q6
        assert cap["预留名额"] == 0
        # 已转接记录仍可查到原主题与等候来历。
        transferred, total = svc.list_transferred()
        assert total == 1
        row = transferred[0]
        assert row["咨询编号"] == "Q6" and row["原主题"] == "播放体验"
        assert "等候来历" in row and row["等候来历"]

    def test_readjudication_never_erases_original_dispatch(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        svc.confirm("Q6", agent_ref=ids["张三"], now=T_OPEN)
        req_count = len(svc.get_order("Q6")["确认请求"])
        result = svc.readjudicate("Q6", new_topic="内容检索", reviewer="复核主管",
                                  reason="关键词命中错误，人工改判", now=T_CONFIRM)
        assert result["ok"] is True
        q6 = svc.get_order("Q6")
        assert q6["原主题"] == "播放体验"          # 原主题快照不变
        assert q6["当前主题"] == "内容检索"
        assert len(q6["改判记录"]) == 1
        assert q6["改判记录"][0]["原主题"] == "播放体验"
        assert len(q6["确认请求"]) == req_count     # 原份派单未抹掉
        assert q6["确认请求"][0]["状态"] == "已确认"
        transferred, _ = svc.list_transferred(keyword="Q6")
        assert transferred[0]["原主题"] == "播放体验"
        assert transferred[0]["改判次数"] == 1

    def test_create_idempotent_by_explicit_code(self, pt_env):
        svc, clock, ids = build_world()
        o1, m1 = svc.create_order({"受理编号": "Q6", "原主题": "播放体验", "所需技能": "技术支持"})
        o2, m2 = svc.create_order({"受理编号": "Q6", "原主题": "播放体验", "所需技能": "技术支持"})
        assert not m1 and not m2
        assert o1["id"] == o2["id"]
        assert len(svc.list_orders()[0]) == 1

    def test_capacity_board_exposes_reserved_remainder(self, pt_env):
        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        board = svc.agent_capacity_board(skill="技术支持", now=T0)
        zs = next(c for c in board if c["坐席姓名"] == "张三")
        assert zs["剩余名额"] == 0
        assert any(d["受理编号"] == "PT-0001" and d["咨询编号"] == "Q6" for d in zs["暂留明细"])
        # 技能过滤不会带出售后服务组。
        assert all(c["技能组"] == "技术支持" for c in board)

    def test_cancel_releases_reservation_and_generic_action_contract(self, pt_env):
        from app.services import service_for

        svc, clock, ids = build_world()
        create_q6(svc)
        svc.on_agent_online(ids["张三"], now=T0)
        assert svc.agent_capacity(ids["张三"], now=T0)["预留名额"] == 1
        result = svc.cancel("Q6", reason="客户撤回", now=T_OPEN)
        assert result["ok"] is True
        q6 = svc.get_order("Q6")
        assert q6["status"] == "已取消"
        assert q6["确认请求"][0]["状态"] == "已拒绝"
        cap = svc.agent_capacity(ids["张三"], now=T_OPEN)
        assert cap["预留名额"] == 0 and cap["剩余名额"] == 1
        # 通用资源动作入口：取消后再重试，按契约返回 (None, message)。
        module_svc = service_for("pending_transfer")
        entry, message = module_svc.run_action(q6["id"], "重试转接")
        assert entry is None and "已取消" in message
        # 通用登记入口与基类契约一致。
        entry2, missing = module_svc.create_entry({"原主题": "账户登录", "所需技能": "技术支持"})
        assert not missing and entry2 is not None and entry2["status"] == "待转接"


class TestPendingTransferHTTP:
    def test_full_q6_q7_flow_over_http(self, pt_env):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        # 直接用服务层铺数据（同一隔离库）。
        zs = seed("agent", 坐席姓名="张三", 技能组="技术支持", 在线状态="离线",
                  服务上限="2", status="已确认", 登记编号="AGEN-ZS", 负责人="admin",
                  生效版本="v1", 备注说明="")
        seed("agent", 坐席姓名="王五", 技能组="售后服务", 在线状态="在线",
             服务上限="10", status="已确认", 登记编号="AGEN-WW", 负责人="admin",
             生效版本="v1", 备注说明="")
        seed("inquiry", 用户编号="UL1", 咨询内容="在办负载", 登记编号="INQU-LOAD-ZS",
             负责人="张三", status="已确认", pending=False, 登记时间="2026-12-04 07:00",
             咨询渠道="在线客服", 生效版本="v1", 备注说明="")
        seed("inquiry", 用户编号="UQ6", 咨询内容="Q6 卡顿", 登记编号="Q6",
             负责人="客服小美", status="待确认", 登记时间="2026-12-04 08:50",
             咨询渠道="在线客服", 生效版本="v1", 备注说明="")
        seed("inquiry", 用户编号="UQ7", 咨询内容="Q7 断续", 登记编号="Q7",
             负责人="客服小美", status="待确认", 登记时间="2026-12-04 08:55",
             咨询渠道="在线客服", 生效版本="v1", 备注说明="")

        # 登记 Q6
        r = client.post("/api/pending-transfers", json={
            "咨询编号": "Q6", "原主题": "播放体验", "所需技能": "技术支持",
            "创建人": "客服小美", "now": T0.isoformat(),
        })
        assert r.status_code == 200 and r.json()["ok"] is True
        # 坐席上线触发通知
        r = client.post(f"/api/agents/{zs}/online", json={"now": T0.isoformat()})
        body = r.json()
        assert body["ok"] is True and len(body["dispatched"]) == 1
        # 重试（回包中断后）幂等
        r = client.post("/api/pending-transfers/Q6/retry", json={"now": T_OPEN.isoformat()})
        assert r.json()["code"] == "SAME_ACCEPTANCE"
        # 主管人工调度合并
        r = client.post("/api/pending-transfers/Q6/manual-dispatch",
                        json={"operator": "主管", "now": T_OPEN.isoformat()})
        assert r.json()["code"] == "DUPLICATE_ACTIVE"
        # 登记 Q7 并尝试分给张三 → 容量冲突
        client.post("/api/pending-transfers", json={
            "咨询编号": "Q7", "原主题": "播放体验", "所需技能": "技术支持", "now": T0.isoformat()})
        r = client.post("/api/pending-transfers/Q7/dispatch",
                        json={"agent_ref": "张三", "now": T_OPEN.isoformat()})
        conflict = r.json()
        assert conflict["ok"] is False and conflict["code"] == "CAPACITY_CONFLICT"
        # 重开 Q6 看容量与上次请求状态
        from urllib.parse import quote

        r = client.get(f"/api/pending-transfers/Q6/capacity?now={quote(T_OPEN.isoformat())}")
        cap_view = r.json()
        assert cap_view["last_request_status"] == "待确认"
        assert cap_view["capacity"]["剩余名额"] == 0
        # 过期释放
        r = client.post("/api/pending-transfers/Q6/expire", json={"now": T_EXPIRE.isoformat()})
        assert r.json()["count"] == 1
        # Q7 重新领取并确认
        r = client.post("/api/pending-transfers/Q7/reclaim",
                        json={"agent_ref": "张三", "now": T_EXPIRE.isoformat()})
        assert r.json()["ok"] is True
        r = client.post("/api/pending-transfers/Q7/confirm",
                        json={"agent_ref": "张三", "now": T_CONFIRM.isoformat()})
        assert r.json()["code"] == "CONFIRMED"
        # 容量看板
        r = client.get("/api/agent-capacity?skill=技术支持")
        zs_cap = next(c for c in r.json()["items"] if c["坐席姓名"] == "张三")
        assert zs_cap["在办咨询数"] == 2 and zs_cap["预留名额"] == 0
        # 已转接记录保留原主题/来历
        r = client.get("/api/pending-transfers/transferred")
        transferred = r.json()["items"]
        q7_row = next(x for x in transferred if x["咨询编号"] == "Q7")
        assert q7_row["原主题"] == "播放体验" and q7_row["等候来历"]
        # 通用模块资源接口也能列出新模块
        r = client.get("/api/pending_transfer?size=50")
        assert r.status_code == 200 and r.json()["total"] == 2
        # 详情 404 契约
        assert client.get("/api/pending-transfers/NO-SUCH").status_code == 404
