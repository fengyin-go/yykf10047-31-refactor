"""偏差受理共用流程。

观测记录与废液处理登记时各自的资料核对、偏差构造原本各写了一遍，本模块把它们
收拢为同一条受理线：

1. 登记时按来源做资料核对，形成按来源可领的「复核件」进入偏差工作台暂存区；
2. 偏差经办人按归属班组领取，领取瞬间固化实际用于判断的日期凭证；
3. 凭原领件凭证与当前资料重新核对后，办理偏差确认（写入正式偏差台账）或退回
   更正（回写来源台账），确认动作按状态幂等，重试不会重复登记。

复核件自带来源标识与各自的日期凭证，观测只认仪器校准日期、废液只认产生日期，
两类凭证结构上不可互套。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.services.base import DomainRejected
from app.store import store

INTAKE_MODULE = "intake"
DEVIATION_MODULE = "deviation"
SOURCE_OBSERVATION = "observation"
SOURCE_WASTE = "waste"
SOURCE_MODULES = (SOURCE_OBSERVATION, SOURCE_WASTE)

STATUS_WAITING = "待领取"
STATUS_CLAIMED = "待处理"
STATUS_CONFIRMED = "已确认"
STATUS_RETURNED = "已退回"
ACTIVE_STATUSES = (STATUS_WAITING, STATUS_CLAIMED)
TERMINAL_STATUSES = (STATUS_CONFIRMED, STATUS_RETURNED)

# 观测与废液的凭证字段刻意不同名、不同结构，防止把废液日期凭证套给观测。
_OBS_EVIDENCE_FIELDS = ("观测时间", "仪器名称", "判定校准日期")
_WASTE_EVIDENCE_FIELDS = ("产生日期", "受理判断日期", "间隔天数")


def parse_iso_date(raw: Any, field_name: str) -> date:
    """严格解析 YYYY-MM-DD；数字、缺失或其他格式一律视为不可用日期资料。"""
    if isinstance(raw, bool) or not isinstance(raw, str) or not raw.strip():
        raise DomainRejected(f"{field_name}必须为YYYY-MM-DD格式的合法日期，收到：{raw!r}")
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise DomainRejected(f"{field_name}必须为YYYY-MM-DD格式的合法日期，收到：{raw!r}")


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class IntakeService:
    """偏差工作台暂存区（intake 模块）的受理、领取与处置服务。"""

    MODULE = INTAKE_MODULE

    # ------------------------------------------------------------------ 登记受理
    def build_review(
        self,
        *,
        source: str,
        entry: dict[str, Any],
        team: str,
        description: str,
        impact: str,
        correction: str,
        found_at: str,
        evidence: dict[str, Any],
    ) -> dict[str, Any]:
        """资料核对命中后构造复核件。运行在来源登记的写事务内，随登记一起提交或回滚。"""
        if source not in SOURCE_MODULES:
            raise DomainRejected(f"未知偏差来源：{source}")
        allowed = _OBS_EVIDENCE_FIELDS if source == SOURCE_OBSERVATION else _WASTE_EVIDENCE_FIELDS
        unexpected = set(evidence) - set(allowed)
        if unexpected:
            # 凭证字段按来源隔离，废液的日期凭证字段不允许出现在观测复核件上。
            raise DomainRejected(
                f"{source}复核件不接受日期凭证字段：{'、'.join(sorted(unexpected))}")
        evidence = dict(evidence, 来源=source)
        rows = store.rows(INTAKE_MODULE)
        item = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "source": source,
            "source_id": entry["id"],
            "status": STATUS_WAITING,
            "pending": True,
            "abnormal": True,
            "team": team,
            "偏差描述": description,
            "发现时间": found_at,
            "影响评估": impact,
            "纠正措施": correction,
            # 实际用于判断的日期凭证 + 原始登记快照，支持事后回查。
            "evidence": evidence,
            "original": self._snapshot_source(source, entry),
            "claim": None,
            "result": None,
        }
        rows.append(item)
        # 来源台账回写受理标记（额外字段，不动原有字段与状态流转）。
        entry["abnormal"] = True
        entry["复核件编号"] = item["id"]
        entry["受理状态"] = STATUS_WAITING
        return item

    @staticmethod
    def _snapshot_source(source: str, entry: dict[str, Any]) -> dict[str, Any]:
        if source == SOURCE_OBSERVATION:
            keys = ("观测时间", "观测指标", "测量数值", "仪器编号", "负责人")
        else:
            keys = ("废液类型", "产生日期", "处理方式", "处理结果", "负责人")
        return {"source": source, "source_id": entry["id"], **{k: entry.get(k) for k in keys}}

    # ------------------------------------------------------------------ 查询
    def list_reviews(
        self,
        *,
        source: str | None = None,
        status: str | None = None,
        team: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(INTAKE_MODULE))
        if source:
            rows = [row for row in rows if row["source"] == source]
        if status:
            rows = [row for row in rows if row["status"] == status]
        if team:
            rows = [row for row in rows if row["team"] == team]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_review(self, item_id: int) -> dict[str, Any] | None:
        item = store.find(INTAKE_MODULE, item_id)
        if item is None:
            return None
        detail = dict(item)
        # 同时给出登记时快照与当前原始登记，凭证可双向回查。
        detail["原始登记"] = store.find(item["source"], item["source_id"])
        return detail

    # ------------------------------------------------------------------ 领取
    def claim(self, item_id: int, team: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit(INTAKE_MODULE, *SOURCE_MODULES):
            item = store.find(INTAKE_MODULE, item_id)
            if item is None:
                return None, f"复核件 {item_id} 不存在或已归档"
            if item["status"] != STATUS_WAITING:
                return None, f"复核件 {item_id} 当前为「{item['status']}」，不能重复领取"
            if not team or team != item.get("team"):
                return None, "班组归属不符，缺少归属的复核件不能签领偏差确认"
            item["claim"] = {
                "team": team,
                "claimed_at": _now_text(),
                # 领取瞬间固化日期凭证，之后资料更正也能按原领件凭证解释。
                "voucher": self._current_voucher(item),
            }
            item["status"] = STATUS_CLAIMED
            self._writeback_source(item, {"受理状态": STATUS_CLAIMED})
            return item, f"已领取{self._source_label(item)}复核件 {item_id}"

    # ------------------------------------------------------------------ 退回更正
    def return_review(
        self, item_id: int, team: str, reason: str
    ) -> tuple[dict[str, Any] | None, str]:
        reason = (reason or "").strip() or "资料更正后原判定不再成立，退回重核"
        with store.edit(INTAKE_MODULE, *SOURCE_MODULES):
            item = store.find(INTAKE_MODULE, item_id)
            if item is None:
                return None, f"复核件 {item_id} 不存在或已归档"
            problem = self._guard_claimed(item, team)
            if problem:
                return None, problem
            item["status"] = STATUS_RETURNED
            item["pending"] = False
            item["result"] = {
                "action": "退回更正",
                "team": team,
                "at": _now_text(),
                "reason": reason,
                "voucher": item["claim"]["voucher"],
                "current_evidence": self._current_voucher(item),
            }
            self._writeback_source(item, {
                "受理状态": STATUS_RETURNED,
                "退回原因": reason,
            })
            return item, f"复核件 {item_id} 已退回更正：{reason}"

    # ------------------------------------------------------------------ 偏差确认
    def confirm(self, item_id: int, team: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit(INTAKE_MODULE, DEVIATION_MODULE, *SOURCE_MODULES):
            item = store.find(INTAKE_MODULE, item_id)
            if item is None:
                return None, f"复核件 {item_id} 不存在或已归档"
            # 幂等：回包中断后的重试只回放既有结果，绝不第二次写正式偏差台账。
            if item["status"] == STATUS_CONFIRMED:
                deviation_id = (item.get("result") or {}).get("deviation_id")
                return item, f"复核件 {item_id} 已完成偏差确认（偏差台账编号 {deviation_id}），未重复登记"
            problem = self._guard_claimed(item, team)
            if problem:
                return None, problem
            holds, explanation, current_evidence = self._reevaluate(item)
            if not holds:
                # 不写正式偏差台账、不改状态，由经办人走退回更正流程。
                return None, f"按原领件凭证核对后不能办理确认：{explanation}，请退回重核"
            deviation_rows = store.rows(DEVIATION_MODULE)
            deviation = {
                "id": max((int(row.get("id", 0)) for row in deviation_rows), default=0) + 1,
                "偏差描述": item["偏差描述"],
                "发现时间": item["发现时间"],
                "影响评估": item["影响评估"],
                "纠正措施": item["纠正措施"],
                "负责人": team,
                "附注": f"来源于{self._source_label(item)}登记#{item['source_id']}的复核件#{item['id']}",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "来源模块": item["source"],
                "来源登记": item["source_id"],
                "复核件编号": item["id"],
            }
            deviation_rows.append(deviation)
            item["status"] = STATUS_CONFIRMED
            item["pending"] = False
            item["result"] = {
                "action": "偏差确认",
                "team": team,
                "at": _now_text(),
                "deviation_id": deviation["id"],
                "reason": explanation,
                "voucher": item["claim"]["voucher"],
                "current_evidence": current_evidence,
            }
            self._writeback_source(item, {
                "受理状态": STATUS_CONFIRMED,
                "偏差编号": deviation["id"],
                "处置结果": explanation,
            })
            return item, f"复核件 {item_id} 已办理偏差确认，正式偏差台账编号 {deviation['id']}"

    # ------------------------------------------------------------------ 共用核对
    def _guard_claimed(self, item: dict[str, Any], team: str) -> str | None:
        """只有真正被本班组领取、且仍在本轮受理中的复核件才能办理处置。"""
        claim = item.get("claim")
        if item["status"] != STATUS_CLAIMED or not claim:
            return f"复核件 {item['id']} 尚未领取或已处理结束，不能办理偏差处置"
        if not team or team != claim.get("team") or team != item.get("team"):
            return "班组归属与领件凭证不符，缺少归属不能签偏差确认"
        return None

    def _reevaluate(
        self, item: dict[str, Any]
    ) -> tuple[bool, str, dict[str, Any]]:
        """按来源分别重新核对，凭证结构互不相通，杜绝跨来源套用日期凭证。"""
        if item["source"] == SOURCE_OBSERVATION:
            return self._reevaluate_observation(item)
        return self._reevaluate_waste(item)

    def _reevaluate_observation(
        self, item: dict[str, Any]
    ) -> tuple[bool, str, dict[str, Any]]:
        source = store.find(SOURCE_OBSERVATION, item["source_id"])
        voucher = item["claim"]["voucher"]
        if source is None:
            return False, "原观测登记已不存在", voucher
        try:
            obs_date = parse_iso_date(source.get("观测时间"), "观测时间")
        except DomainRejected as rejected:
            return False, rejected.message, voucher
        instrument = next(
            (row for row in store.rows("instrument")
             if row.get("仪器名称") == source.get("仪器编号")),
            None,
        )
        if instrument is None:
            return False, f"仪器{source.get('仪器编号', '')}的校准资料已缺失", voucher
        try:
            cal_date = parse_iso_date(instrument.get("校准日期"), "仪器校准日期")
        except DomainRejected as rejected:
            return False, rejected.message, voucher
        current = {
            "来源": SOURCE_OBSERVATION,
            "观测时间": str(obs_date),
            "仪器名称": instrument.get("仪器名称"),
            "判定校准日期": str(cal_date),
        }
        voucher_cal = voucher.get("判定校准日期")
        if cal_date < obs_date:
            holds = True
            explanation = (
                f"领件凭证记录校准日期{voucher_cal}早于观测时间{obs_date}，"
                f"当前校准日期仍为{cal_date}，仪器超期判定成立"
            )
        else:
            holds = False
            explanation = (
                f"领件凭证记录校准日期{voucher_cal}早于观测时间{obs_date}，"
                f"但校准期限已更正为{cal_date}（不早于观测时间），原观测不再超期"
            )
        return holds, explanation, current

    def _reevaluate_waste(
        self, item: dict[str, Any]
    ) -> tuple[bool, str, dict[str, Any]]:
        source = store.find(SOURCE_WASTE, item["source_id"])
        voucher = item["claim"]["voucher"]
        if source is None:
            return False, "原废液登记已不存在", voucher
        try:
            produced = parse_iso_date(source.get("产生日期"), "产生日期")
        except DomainRejected as rejected:
            return False, rejected.message, voucher
        today = date.today()
        days = (today - produced).days
        current = {
            "来源": SOURCE_WASTE,
            "产生日期": str(produced),
            "受理判断日期": str(today),
            "间隔天数": days,
        }
        if days > 30:
            holds = True
            explanation = (
                f"领件凭证记录产生日期{produced}，距受理判断日{today}已{days}天，"
                "超过30天未处理的判定成立"
            )
        else:
            holds = False
            explanation = (
                f"领件凭证记录产生日期{produced}，距受理判断日{today}为{days}天，"
                "已不满足超30天未处理"
            )
        return holds, explanation, current

    def _current_voucher(self, item: dict[str, Any]) -> dict[str, Any]:
        """领取/处置瞬间实际用于判断的日期凭证，只取本来源对应的资料。"""
        if item["source"] == SOURCE_OBSERVATION:
            source = store.find(SOURCE_OBSERVATION, item["source_id"]) or {}
            instrument = next(
                (row for row in store.rows("instrument")
                 if row.get("仪器名称") == source.get("仪器编号")),
                {},
            )
            return {
                "来源": SOURCE_OBSERVATION,
                "观测时间": source.get("观测时间"),
                "仪器名称": source.get("仪器编号"),
                "判定校准日期": instrument.get("校准日期"),
            }
        source = store.find(SOURCE_WASTE, item["source_id"]) or {}
        produced_raw = source.get("产生日期", "")
        try:
            produced = parse_iso_date(produced_raw, "产生日期")
            days = (date.today() - produced).days
        except DomainRejected:
            return {"来源": SOURCE_WASTE, "产生日期": produced_raw, "受理判断日期": None,
                    "间隔天数": None}
        return {
            "来源": SOURCE_WASTE,
            "产生日期": str(produced),
            "受理判断日期": str(date.today()),
            "间隔天数": days,
        }

    @staticmethod
    def _writeback_source(item: dict[str, Any], changes: dict[str, Any]) -> None:
        source = store.find(item["source"], item["source_id"])
        if source is not None:
            source.update(changes)

    @staticmethod
    def _source_label(item: dict[str, Any]) -> str:
        return "观测记录" if item["source"] == SOURCE_OBSERVATION else "废液处理"


intake_service = IntakeService()
