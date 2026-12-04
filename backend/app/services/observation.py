"""观测记录领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

偏差资料核对已收拢到 app.services.intake 的共用受理流程，本服务只保留观测
口径：仪器校准日期早于观测时间即视为超期使用，生成按观测来源可领的复核件。
观测时间或校准日期不是合法 YYYY-MM-DD 日期时（含数字校准值），登记整体回滚。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.intake import (
    SOURCE_OBSERVATION,
    intake_service,
    parse_iso_date,
)


class ObservationService(BaseModuleService):
    MODULE = "observation"
    ENTITY = "观测记录"
    OPERATION_TERM = "记录确认"
    ACTION_HOLD = None
    EXTRA_MODULES = ("intake",)
    LIST_FIELDS = ["观测时间", "观测指标", "测量数值", "仪器编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["观测时间", "观测指标", "测量数值"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"记录确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        inst_id = entry.get("仪器编号", "")
        # 数字/非法观测时间在核对前即拒绝，整笔登记回滚。
        obs_date = parse_iso_date(entry.get("观测时间"), "观测时间")
        for row in self._instrument_rows():
            if row.get("仪器名称", "") != inst_id:
                continue
            # 校准日期无法解析（含数字校准值）同样判定资料不合格，登记回滚。
            cal_date = parse_iso_date(row.get("校准日期"), "仪器校准日期")
            if cal_date < obs_date:
                intake_service.build_review(
                    source=SOURCE_OBSERVATION,
                    entry=entry,
                    team=entry.get("负责人", ""),
                    description=f"仪器{inst_id}校准过期后仍在使用",
                    impact="数据可信度下降",
                    correction="重新校准后复测",
                    found_at=entry.get("观测时间"),
                    evidence={
                        "观测时间": str(obs_date),
                        "仪器名称": inst_id,
                        "判定校准日期": str(cal_date),
                    },
                )
            return
        # 保留原口径：找不到对应仪器资料时不构造偏差，登记照常保存。

    @staticmethod
    def _instrument_rows():
        from app.store import store
        return store.rows("instrument")
