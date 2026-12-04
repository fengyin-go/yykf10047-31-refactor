# 偏差受理共用流程测试：观测/废液资料核对收拢、领取凭证、确认/退回与幂等。
import json
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.services import base as base_module
from app.services import SERVICES
from app.services import intake as intake_module
from app.services.base import DomainRejected
from app.services.intake import (
    SOURCE_OBSERVATION,
    SOURCE_WASTE,
    STATUS_CLAIMED,
    STATUS_CONFIRMED,
    STATUS_RETURNED,
    STATUS_WAITING,
    intake_service,
    parse_iso_date,
)
from app.store import Store
import app.store as store_module


TEAM = "班组甲"
OTHER_TEAM = "班组乙"
BACKEND_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    """每个用例独立数据库并重置全局 store，避免种子数据互相干扰。"""
    db_path = tmp_path / "intake-case.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", str(db_path))
    fresh = Store()
    fresh.reset()
    # 服务基类与受理服务在模块命名空间里直接持有 store 引用，需要一并替换。
    monkeypatch.setattr(store_module, "store", fresh)
    monkeypatch.setattr(base_module, "store", fresh)
    monkeypatch.setattr(intake_module, "store", fresh)
    return fresh


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ApiClient:
    """直连真实 uvicorn 进程的最小 HTTP 客户端，仅依赖标准库。"""

    def __init__(self, base_url: str):
        self.base_url = base_url

    def _call(self, method: str, path: str, payload=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:  # pragma: no cover - 兜底
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def get(self, path: str):
        return self._call("GET", path)

    def post(self, path: str, json=None):  # noqa: A002 - 对齐 requests 风格
        return self._call("POST", path, json)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """在独立数据库上启动真实服务进程，覆盖路由层与服务层全链路。"""
    port = _free_port()
    db_path = tmp_path / "http-case.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", str(db_path))
    seed_db = Store()
    seed_db.reset()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=BACKEND_ROOT,
        env={**__import__("os").environ, "WORKBENCH_DB": str(db_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    api = ApiClient(f"http://127.0.0.1:{port}")
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            status, body = api.get("/api/health")
            if status == 200 and body.get("ok"):
                break
        except OSError:
            time.sleep(0.2)
    else:
        proc.kill()
        raise RuntimeError("后端测试服务未在限定时间内就绪")
    yield api, db_path
    proc.terminate()
    proc.wait(timeout=10)


def _instrument(store, name, cal_date):
    entry, errs = SERVICES["instrument"].create_entry({
        "仪器名称": name, "校准日期": cal_date, "校准结果": "合格", "负责人": TEAM})
    assert not errs
    return entry


def _observation(store, instrument, obs_date="2026-12-01"):
    return SERVICES["observation"].create_entry({
        "观测时间": obs_date, "观测指标": "吸光度", "测量数值": "0.8",
        "仪器编号": instrument, "负责人": TEAM})


def _waste(store, produced, liquid="有机废液"):
    return SERVICES["waste"].create_entry({
        "废液类型": liquid, "产生日期": produced, "处理方式": "委外", "负责人": TEAM})


class TestRegistrationIntake:
    def test_numeric_calibration_rolls_back_observation(self, isolated_store):
        """数字校准值无法解析时观测登记失败，观测与复核件都不落库。"""
        _instrument(isolated_store, "光谱仪B", 20261101)
        before_obs = len(isolated_store.rows("observation"))
        entry, errors = _observation(isolated_store, "光谱仪B")
        assert entry is None
        assert errors and "合法日期" in errors[0]
        assert len(isolated_store.rows("observation")) == before_obs
        assert isolated_store.rows("intake") == []

    def test_numeric_observation_date_rolls_back(self, isolated_store):
        _instrument(isolated_store, "光谱仪A", "2026-11-01")
        entry, errors = _observation(isolated_store, "光谱仪A", obs_date=20261201)
        assert entry is None and errors
        assert isolated_store.rows("intake") == []

    def test_overdue_observation_creates_claimable_review(self, isolated_store):
        _instrument(isolated_store, "光谱仪A", "2026-11-01")
        entry, errors = _observation(isolated_store, "光谱仪A")
        assert not errors and entry["abnormal"]
        items, total = intake_service.list_reviews(source=SOURCE_OBSERVATION)
        assert total == 1
        item = items[0]
        assert item["status"] == STATUS_WAITING
        assert item["team"] == TEAM
        assert item["evidence"] == {
            "来源": SOURCE_OBSERVATION,
            "观测时间": "2026-12-01",
            "仪器名称": "光谱仪A",
            "判定校准日期": "2026-11-01",
        }
        assert item["original"]["source_id"] == entry["id"]

    def test_instrument_not_found_keeps_original_calibre(self, isolated_store):
        """找不到仪器资料时不构造偏差，登记照常保存（原口径保留）。"""
        entry, errors = _observation(isolated_store, "不存在的仪器")
        assert not errors and entry is not None
        assert not entry.get("abnormal")
        assert isolated_store.rows("intake") == []

    def test_waste_over_30_days_creates_review(self, isolated_store):
        produced = (date.today() - timedelta(days=31)).strftime("%Y-%m-%d")
        entry, errors = _waste(isolated_store, produced)
        assert not errors and entry["abnormal"]
        items, total = intake_service.list_reviews(source=SOURCE_WASTE)
        assert total == 1
        assert items[0]["evidence"]["产生日期"] == produced
        assert items[0]["evidence"]["间隔天数"] > 30

    def test_unparsable_waste_date_still_saves_draft(self, isolated_store):
        """不能解析的废液原日期：草稿可保存，仅不进入偏差受理。"""
        entry, errors = _waste(isolated_store, "去年腊月", liquid="无机废液")
        assert entry is not None and not errors
        assert entry["status"] == "草稿" and not entry.get("abnormal")
        assert isolated_store.rows("intake") == []

    def test_evidence_shapes_are_not_interchangeable(self, isolated_store):
        _instrument(isolated_store, "光谱仪A", "2026-11-01")
        _observation(isolated_store, "光谱仪A")
        _waste(isolated_store, (date.today() - timedelta(days=40)).strftime("%Y-%m-%d"))
        obs = intake_service.list_reviews(source=SOURCE_OBSERVATION)[0][0]
        waste = intake_service.list_reviews(source=SOURCE_WASTE)[0][0]
        assert "判定校准日期" in obs["evidence"]
        assert "产生日期" not in obs["evidence"]
        assert "产生日期" in waste["evidence"]
        assert "判定校准日期" not in waste["evidence"]
        assert obs["evidence"]["来源"] == SOURCE_OBSERVATION
        assert waste["evidence"]["来源"] == SOURCE_WASTE

    def test_build_review_rejects_cross_source_evidence(self, isolated_store):
        """共用构造流程在入口处拒绝跨来源凭证，废液日期不能套给观测。"""
        entry = _instrument(isolated_store, "光谱仪A", "2026-11-01")
        with pytest.raises(DomainRejected, match="不接受日期凭证字段"):
            intake_service.build_review(
                source=SOURCE_OBSERVATION,
                entry=entry,
                team=TEAM,
                description="x", impact="x", correction="x", found_at="2026-12-01",
                evidence={"观测时间": "2026-12-01", "产生日期": "2026-10-01"})
        assert isolated_store.rows("intake") == []


class TestClaimAndAttribution:
    def _two_reviews(self, store):
        _instrument(store, "光谱仪A", "2026-11-01")
        _observation(store, "光谱仪A")
        _waste(store, (date.today() - timedelta(days=45)).strftime("%Y-%m-%d"))
        return intake_service.list_reviews()[0]

    def test_same_team_claims_both_sources_with_own_dates(self, isolated_store):
        items = self._two_reviews(isolated_store)
        ids = {item["source"]: item["id"] for item in items}
        obs_claim, msg = intake_service.claim(ids[SOURCE_OBSERVATION], TEAM)
        waste_claim, msg2 = intake_service.claim(ids[SOURCE_WASTE], TEAM)
        assert obs_claim["status"] == STATUS_CLAIMED
        assert waste_claim["status"] == STATUS_CLAIMED
        assert obs_claim["claim"]["voucher"]["判定校准日期"] == "2026-11-01"
        assert waste_claim["claim"]["voucher"]["产生日期"]
        # 两件各自使用的日期可回查，互不混用。
        assert "产生日期" not in obs_claim["claim"]["voucher"]
        assert "判定校准日期" not in waste_claim["claim"]["voucher"]

    def test_foreign_team_cannot_claim(self, isolated_store):
        items = self._two_reviews(isolated_store)
        item = items[0]
        result, message = intake_service.claim(item["id"], OTHER_TEAM)
        assert result is None and "归属" in message
        assert isolated_store.rows("intake")[0]["status"] == STATUS_WAITING

    def test_double_claim_rejected(self, isolated_store):
        items = self._two_reviews(isolated_store)
        item_id = items[0]["id"]
        intake_service.claim(item_id, TEAM)
        again, message = intake_service.claim(item_id, TEAM)
        assert again is None and "不能重复领取" in message

    def test_confirm_without_claim_rejected(self, isolated_store):
        items = self._two_reviews(isolated_store)
        result, message = intake_service.confirm(items[0]["id"], TEAM)
        assert result is None and "尚未领取" in message


class TestCorrectionAfterClaim:
    def test_observation_confirm_explained_by_original_voucher(self, isolated_store):
        """领取后校准期限更正：按原领件凭证解释须送回重核，且不写正式台账。"""
        inst = _instrument(isolated_store, "光谱仪A", "2026-11-01")
        entry, _ = _observation(isolated_store, "光谱仪A")
        item = intake_service.list_reviews(source=SOURCE_OBSERVATION)[0][0]
        intake_service.claim(item["id"], TEAM)
        with isolated_store.edit("instrument"):
            isolated_store.find("instrument", inst["id"])["校准日期"] = "2026-12-10"
        baseline = len(isolated_store.rows("deviation"))
        result, message = intake_service.confirm(item["id"], TEAM)
        assert result is None
        assert "2026-11-01" in message and "2026-12-10" in message and "不再超期" in message
        # 正式偏差台账没有提前写入。
        assert len(isolated_store.rows("deviation")) == baseline
        assert isolated_store.find("intake", item["id"])["status"] == STATUS_CLAIMED

    def test_claimed_waste_still_processable_after_observation_returned(self, isolated_store):
        inst = _instrument(isolated_store, "光谱仪A", "2026-11-01")
        _observation(isolated_store, "光谱仪A")
        waste_entry, _ = _waste(
            isolated_store, (date.today() - timedelta(days=45)).strftime("%Y-%m-%d"))
        obs_item, waste_item = intake_service.list_reviews()[0]
        intake_service.claim(obs_item["id"], TEAM)
        intake_service.claim(waste_item["id"], TEAM)
        with isolated_store.edit("instrument"):
            isolated_store.find("instrument", inst["id"])["校准日期"] = "2026-12-10"
        # 观测确认受阻后退回更正。
        blocked, _ = intake_service.confirm(obs_item["id"], TEAM)
        assert blocked is None
        returned, ret_msg = intake_service.return_review(obs_item["id"], TEAM, "校准更正退回")
        assert returned["status"] == STATUS_RETURNED
        obs_row = isolated_store.find("observation", obs_item["source_id"])
        assert obs_row["受理状态"] == STATUS_RETURNED and obs_row["退回原因"]
        # 同班组另一件已领废液仍可正常办理。
        confirmed, conf_msg = intake_service.confirm(waste_item["id"], TEAM)
        assert confirmed["status"] == STATUS_CONFIRMED
        assert "偏差台账编号" in conf_msg
        waste_row = isolated_store.find("waste", waste_entry["id"])
        assert waste_row["受理状态"] == STATUS_CONFIRMED
        assert waste_row["偏差编号"] == confirmed["result"]["deviation_id"]

    def test_observation_confirm_still_possible_without_correction(self, isolated_store):
        _instrument(isolated_store, "光谱仪A", "2026-11-01")
        _observation(isolated_store, "光谱仪A")
        item = intake_service.list_reviews(source=SOURCE_OBSERVATION)[0][0]
        intake_service.claim(item["id"], TEAM)
        confirmed, message = intake_service.confirm(item["id"], TEAM)
        assert confirmed["status"] == STATUS_CONFIRMED
        deviation = isolated_store.find("deviation", confirmed["result"]["deviation_id"])
        assert deviation["来源模块"] == SOURCE_OBSERVATION
        assert deviation["复核件编号"] == item["id"]


class TestConfirmIdempotency:
    def test_retry_does_not_double_write(self, isolated_store):
        _waste(isolated_store, (date.today() - timedelta(days=40)).strftime("%Y-%m-%d"))
        item = intake_service.list_reviews()[0][0]
        intake_service.claim(item["id"], TEAM)
        first, _ = intake_service.confirm(item["id"], TEAM)
        deviation_id = first["result"]["deviation_id"]
        deviations_after_first = len(isolated_store.rows("deviation"))
        again, message = intake_service.confirm(item["id"], TEAM)
        assert again["result"]["deviation_id"] == deviation_id
        assert len(isolated_store.rows("deviation")) == deviations_after_first
        assert "未重复登记" in message

    def test_terminal_review_cannot_be_processed_again(self, isolated_store):
        _waste(isolated_store, (date.today() - timedelta(days=40)).strftime("%Y-%m-%d"))
        item = intake_service.list_reviews()[0][0]
        intake_service.claim(item["id"], TEAM)
        intake_service.confirm(item["id"], TEAM)
        returned, message = intake_service.return_review(item["id"], TEAM, "x")
        assert returned is None and "已处理结束" in message


class TestOriginalActionsAndLedgers:
    def test_original_confirm_actions_remain_available(self, isolated_store):
        _instrument(isolated_store, "光谱仪A", "2026-11-01")
        obs, _ = _observation(isolated_store, "光谱仪A")
        waste, _ = _waste(
            isolated_store, (date.today() - timedelta(days=40)).strftime("%Y-%m-%d"))
        obs_confirmed, _ = SERVICES["observation"].run_action(obs["id"], "记录确认")
        waste_confirmed, _ = SERVICES["waste"].run_action(waste["id"], "处理确认")
        assert obs_confirmed["status"] == "已确认"
        assert waste_confirmed["status"] == "已确认"

    def test_deviation_module_actions_still_work(self, isolated_store):
        _waste(isolated_store, (date.today() - timedelta(days=40)).strftime("%Y-%m-%d"))
        item = intake_service.list_reviews()[0][0]
        intake_service.claim(item["id"], TEAM)
        confirmed, _ = intake_service.confirm(item["id"], TEAM)
        dev_id = confirmed["result"]["deviation_id"]
        result, _ = SERVICES["deviation"].run_action(dev_id, "偏差确认")
        assert result["status"] == "已确认"

    def test_final_ledgers_only_contain_expected_results(self, isolated_store):
        """观测退回、废液确认后：观测/废液/正式偏差各自只有实际应有的结果。"""
        inst = _instrument(isolated_store, "光谱仪A", "2026-11-01")
        _observation(isolated_store, "光谱仪A")
        _waste(isolated_store, (date.today() - timedelta(days=45)).strftime("%Y-%m-%d"))
        obs_item, waste_item = intake_service.list_reviews()[0]
        intake_service.claim(obs_item["id"], TEAM)
        intake_service.claim(waste_item["id"], TEAM)
        with isolated_store.edit("instrument"):
            isolated_store.find("instrument", inst["id"])["校准日期"] = "2026-12-10"
        intake_service.confirm(obs_item["id"], TEAM)
        intake_service.return_review(obs_item["id"], TEAM, "校准更正退回")
        intake_service.confirm(waste_item["id"], TEAM)
        intake_service.confirm(waste_item["id"], TEAM)  # 模拟回包中断后重试

        intake_rows = isolated_store.rows("intake")
        assert {r["status"] for r in intake_rows} == {STATUS_RETURNED, STATUS_CONFIRMED}
        # 正式偏差台账只新增废液那一笔。
        linked = [r for r in isolated_store.rows("deviation") if r.get("复核件编号")]
        assert len(linked) == 1 and linked[0]["来源模块"] == SOURCE_WASTE
        obs_row = isolated_store.find("observation", obs_item["source_id"])
        waste_row = isolated_store.find("waste", waste_item["source_id"])
        assert obs_row["受理状态"] == STATUS_RETURNED
        assert "偏差编号" not in obs_row
        assert waste_row["受理状态"] == STATUS_CONFIRMED
        assert waste_row["偏差编号"] == linked[0]["id"]


class TestHttpApi:
    def test_workbench_endpoints_and_rollback_payload(self, client):
        api, _ = client
        # 数字校准值导致失败：原接口契约仍是 ok=False，且登记已回滚。
        status, _ = api.post("/api/instrument", json={"values": {
            "仪器名称": "光谱仪B", "校准日期": 20261101, "校准结果": "合格",
            "负责人": TEAM}})
        assert status == 200
        status, body = api.post("/api/observation", json={"values": {
            "观测时间": "2026-12-01", "观测指标": "吸光度", "测量数值": "0.8",
            "仪器编号": "光谱仪B", "负责人": TEAM}})
        assert body["ok"] is False and body["entry"] is None
        assert "合法日期" in body["message"]
        status, obs_listing = api.get(
            "/api/observation?keyword=&page=1&size=200")
        assert all(row.get("仪器编号") != "光谱仪B" for row in obs_listing["items"])

        api.post("/api/instrument", json={"values": {
            "仪器名称": "光谱仪A", "校准日期": "2026-11-01", "校准结果": "合格",
            "负责人": TEAM}})
        api.post("/api/observation", json={"values": {
            "观测时间": "2026-12-01", "观测指标": "吸光度", "测量数值": "0.8",
            "仪器编号": "光谱仪A", "负责人": TEAM}})
        status, listing = api.get(f"/api/intake/reviews?source={SOURCE_OBSERVATION}")
        assert listing["total"] == 1
        item_id = listing["items"][0]["id"]

        status, claim = api.post(
            f"/api/intake/reviews/{item_id}/claim", json={"team": OTHER_TEAM})
        assert claim["ok"] is False

        status, claimed = api.post(
            f"/api/intake/reviews/{item_id}/claim", json={"team": TEAM})
        assert claimed["ok"] and claimed["entry"]["status"] == STATUS_CLAIMED

        status, confirmed = api.post(
            f"/api/intake/reviews/{item_id}/confirm", json={"team": TEAM})
        assert confirmed["ok"] and confirmed["entry"]["status"] == STATUS_CONFIRMED
        status, retry = api.post(
            f"/api/intake/reviews/{item_id}/confirm", json={"team": TEAM})
        assert retry["ok"] and "未重复登记" in retry["message"]

        status, detail = api.get(f"/api/intake/reviews/{item_id}")
        assert detail["原始登记"]["仪器编号"] == "光谱仪A"
        assert detail["claim"]["voucher"]["判定校准日期"] == "2026-11-01"

    def test_waste_draft_with_bad_date_via_http(self, client):
        api, _ = client
        status, body = api.post("/api/waste", json={"values": {
            "废液类型": "无机废液", "产生日期": "无法解析", "处理方式": "委外",
            "负责人": TEAM}})
        assert body["ok"] is True
        status, listing = api.get("/api/intake/reviews")
        assert listing["total"] == 0


def test_parse_iso_date_helper():
    assert parse_iso_date("2026-12-01", "x").isoformat() == "2026-12-01"
    for bad in (20261201, "", None, "2026/12/01", "2026-13-40"):
        with pytest.raises(DomainRejected):
            parse_iso_date(bad, "x")
