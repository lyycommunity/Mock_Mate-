"""方案 C4：应用工厂与路由/CORS 配置的单元测试。"""
import pytest
from fastapi.testclient import TestClient

from backend.main import app as default_app
from backend.main import create_app


class TestAppFactory:
    def test_factory_creates_independent_instances(self):
        a, b = create_app(), create_app()
        assert a is not b
        assert a is not default_app

    def test_route_set_identical(self):
        a = create_app()
        def api_paths(app):
            # 新版 Starlette 用 _IncludedRouter 惰性挂载路由，app.routes 不直接展开，
            # 需用 OpenAPI（HTTP 路由）核对，WS 路由不进 OpenAPI 但由其它用例覆盖。
            return sorted(p for p in app.openapi()["paths"] if p.startswith("/api"))
        assert api_paths(a) == api_paths(default_app)
        assert len(api_paths(a)) >= 30  # 确保路由确实注册了（实际约 38 个）

    def test_cors_whitelist_default(self, monkeypatch):
        monkeypatch.delenv("CORS_ALLOW_ORIGINS", raising=False)
        a = create_app()
        with TestClient(a) as c:
            evil = c.options(
                "/api/status",
                headers={"Origin": "http://evil.com", "Access-Control-Request-Method": "GET"},
            )
            local = c.options(
                "/api/status",
                headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
            )
        assert evil.headers.get("access-control-allow-origin") is None
        assert local.headers.get("access-control-allow-origin") == "http://localhost:5173"

    def test_protected_routes_require_auth(self):
        with TestClient(create_app()) as c:
            assert c.get("/api/history").status_code == 401
            assert c.get("/api/cache/stats").status_code == 401
            assert c.get("/api/interview/session/fake").status_code == 401

    def test_health_ok(self):
        with TestClient(create_app()) as c:
            assert c.get("/api/status").status_code == 200
