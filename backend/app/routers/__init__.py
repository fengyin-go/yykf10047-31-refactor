"""业务路由汇总：偏差工作台固定路径优先注册，通用资源动态路由兜底。"""
from __future__ import annotations

from app.routers import intake, resource

ROUTERS = [intake, resource]
