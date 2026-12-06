"""业务路由汇总：所有模块共用一套资源路由，外加跨模块API路由。"""
from __future__ import annotations

from app.routers import resource
from app.routers import cross_module
from app.routers import settlement

# 固定业务路由必须先于通用 /api/{module} 动态路由注册，
# 否则 /api/settlement/... 会被当成模块名或记录 id。
ROUTERS = [settlement, cross_module, resource]

# Export resource router for backward compatibility
router = resource.router