"""废液处理领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

偏差资料核对已收拢到 app.services.intake 的共用受理流程，本服务只保留废液
口径：产生日期距今超过 30 天即生成按废液来源可领的复核件。产生日期无法解析
时不阻断登记——原草稿仍可保存，仅不进入偏差受理。
"""
from __future__ import annotations

from datetime import date

from app.services.base import BaseModuleService
from app.services.intake import (
    SOURCE_WASTE,
    intake_service,
    parse_iso_date,
)
from app.services.base import DomainRejected


class WasteService(BaseModuleService):
    MODULE = "waste"
    ENTITY = "废液处理"
    OPERATION_TERM = "处理确认"
    ACTION_HOLD = None
    EXTRA_MODULES = ("intake",)
    LIST_FIELDS = ["废液类型", "产生日期", "处理方式", "处理结果", "负责人", "附注"]
    REQUIRED_FIELDS = ["废液类型", "产生日期", "处理方式"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"处理确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        try:
            produced = parse_iso_date(entry.get("产生日期"), "产生日期")
        except DomainRejected:
            # 保留原登记口径：不能解析的旧日期不影响草稿保存，仅不构造复核件。
            return
        today = date.today()
        days = (today - produced).days
        if days > 30:
            intake_service.build_review(
                source=SOURCE_WASTE,
                entry=entry,
                team=entry.get("负责人", ""),
                description=f"废液{entry.get('废液类型', '')}超30天未处理",
                impact="环境污染风险",
                correction="立即安排处理",
                found_at=str(today),
                evidence={
                    "产生日期": str(produced),
                    "受理判断日期": str(today),
                    "间隔天数": days,
                },
            )
