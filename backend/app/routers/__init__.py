"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import pending_transfer, resource

# 待转接办理单的细粒度工作流路由必须在通用 /api/{module} 之前注册，
# 否则 /api/pending-transfers 等路径会被动态模块路径抢先匹配。
ROUTERS = [pending_transfer, resource]
