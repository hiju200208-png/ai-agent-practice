from fastapi.testclient import TestClient
from api.index import app
client=TestClient(app)
def test_health():
    assert client.get("/api/health").status_code==200
def test_mock_routes():
    for q,route in [("법령","regulation"),("예방","prevention")]:
        r=client.post("/api/query",json={"question":q})
        assert r.status_code==200
        assert r.json()["route"]==route
        assert r.json()["mode"]=="MOCK"
        assert not r.json()["sources"]
def test_live_disabled(monkeypatch):
    monkeypatch.setenv("LIVE_ENABLED","0")
    assert client.post("/api/query",json={"question":"test","live":True}).status_code==403
def test_empty():
    assert client.post("/api/query",json={"question":""}).status_code==422

def test_live_wrong_token(monkeypatch):
    monkeypatch.setenv("LIVE_ENABLED","1")
    monkeypatch.setenv("POC_TOKEN","test-token")
    r=client.post("/api/query",json={"question":"test","live":True},headers={"Authorization":"Bearer wrong"})
    assert r.status_code==403
def test_live_missing_token_config(monkeypatch):
    monkeypatch.setenv("LIVE_ENABLED","1")
    monkeypatch.delenv("POC_TOKEN",raising=False)
    assert client.post("/api/query",json={"question":"test","live":True}).status_code==403
def test_too_long():
    assert client.post("/api/query",json={"question":"x"*1001}).status_code==422
