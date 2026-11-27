"""测试全局夹具。"""
import pytest


@pytest.fixture(autouse=True)
def _isolated_checkpoint_dir(tmp_path, monkeypatch):
    """方案 D3：把面试断点写到临时目录，避免测试污染真实 data/sessions。"""
    monkeypatch.setattr("backend.mock_interview.api_router.DATA_DIR", tmp_path)
