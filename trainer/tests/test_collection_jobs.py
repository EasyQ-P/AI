"""7.4.6 데이터 재수집. 인터넷 없이 가짜 opener로 받기를 확인한다."""

import io
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from sqlalchemy import select

import modules.collect as collect
from app.core.errors import Code
from app.db.models import RegFault, RegJob
from app.jobs import runner as runner_module
from app.jobs.finalize import finalize_collection
from app.jobs.worker import JobCancelled, JobContext
from modules.collect import SourceExcluded, collect_sources, url_problem
from modules.collect.job import run_collect_job

KEY = {"X-API-Key": "test-key"}
URL = "https://example.org/files/lecture.pdf"


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, headers: dict):
        super().__init__(body)
        self.headers = headers


def fake_opener(body: bytes = b"%PDF-1.4 test", headers=None, error=None):
    def opener(url, timeout):
        if error is not None:
            raise error
        return FakeResponse(body, {"Content-Type": "application/pdf"} if headers is None else headers)

    return opener


def source(name="lecture 1", url=URL, license_name="CC BY-NC-SA 4.0") -> dict:
    return {"name": name, "url": url, "license": license_name}


def only_reason(manifest: dict) -> str:
    assert manifest["collected"] == []
    return manifest["excluded"][0]["reason"]


def test_allowed_source_is_saved_with_manifest(tmp_path):
    manifest = collect_sources([source(license_name="cc by-nc-sa  4.0")], tmp_path, opener=fake_opener())
    item = manifest["collected"][0]
    assert item["file"] == "lecture_1.pdf"
    assert (tmp_path / item["file"]).read_bytes() == b"%PDF-1.4 test"
    assert item["bytes"] == 13 and len(item["sha256"]) == 64
    assert item["content_type"] == "application/pdf" and item["url"] == URL
    assert json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8")) == manifest


@pytest.mark.parametrize("license_name", ["", "unknown", "CC BY-ND 4.0", "All rights reserved"])
def test_unclear_license_is_excluded(tmp_path, license_name):
    manifest = collect_sources([source(license_name=license_name)], tmp_path,
                               opener=fake_opener(error=AssertionError("must not connect")))
    assert only_reason(manifest) == "unclear license"


@pytest.mark.parametrize("url", [
    "http://example.org/a.pdf",
    "file:///etc/passwd",
    "https://aihub.or.kr/data.zip",
    "https://api.AIHub.or.kr./data.zip",
    "https://user:pw@example.org/a.pdf",
    "https:///a.pdf",
])
def test_blocked_url_is_excluded(tmp_path, url):
    manifest = collect_sources([source(url=url)], tmp_path,
                               opener=fake_opener(error=AssertionError("must not connect")))
    assert only_reason(manifest) == url_problem(url)


@pytest.mark.parametrize("error, reason", [
    (urllib.error.URLError("no route"), "connection failed: URLError"),
    # fp가 None이면 3.9에서는 속성을 읽을 때 KeyError가 나서 시험 수집이 실패한다
    (urllib.error.HTTPError(URL, 404, "nope", {}, io.BytesIO()), "connection failed: HTTP 404"),
    (TimeoutError(), "connection failed: TimeoutError"),
])
def test_connection_failure_is_excluded_and_others_continue(tmp_path, error, reason):
    def opener(url, timeout):
        if url.endswith("bad.pdf"):
            raise error
        return FakeResponse(b"ok", {})

    manifest = collect_sources([source("a", "https://example.org/bad.pdf"), source("b")], tmp_path,
                               opener=opener)
    assert manifest["excluded"] == [{"index": 1, "name": "a", "reason": reason}]
    assert [item["name"] for item in manifest["collected"]] == ["b"]


@pytest.mark.parametrize("headers", [{"Content-Length": "11"}, {}])
def test_too_large_file_is_excluded(tmp_path, headers):
    manifest = collect_sources([source()], tmp_path, opener=fake_opener(b"x" * 11, headers), max_bytes=10)
    assert only_reason(manifest) == "larger than 10 bytes"
    assert [path.name for path in tmp_path.iterdir()] == ["manifest.json"]


def test_cut_off_download_is_excluded(tmp_path):
    manifest = collect_sources([source()], tmp_path, opener=fake_opener(b"abc", {"Content-Length": "10"}))
    assert only_reason(manifest) == "connection failed: incomplete download"


def test_file_names_stay_inside_folder_and_do_not_collide(tmp_path):
    sources = [source("../../etc/x"), source("manifest", "https://example.org/a.json"),
               source("Same"), source("same")]
    manifest = collect_sources(sources, tmp_path / "out", opener=fake_opener())
    assert [item["file"] for item in manifest["collected"]] == [
        "etc_x.pdf", "manifest-2.json", "Same.pdf", "same-2.pdf"]
    assert [path.name for path in tmp_path.iterdir()] == ["out"]


def test_redirect_to_blocked_url_is_refused():
    handler = collect._CheckedRedirect()
    request = urllib.request.Request(URL)
    with pytest.raises(SourceExcluded):
        handler.redirect_request(request, None, 302, "Found", {}, "http://example.org/a.pdf")


def test_job_handler_reports_result_and_stops_on_cancel(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "open_url", fake_opener())
    payload = {"job_id": "collect-0001", "sources": [source(), source(license_name="x")],
               "raw_root": str(tmp_path / "raw")}
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    ctx = JobContext(job_dir, payload)
    result = run_collect_job(ctx)
    assert (result["collected"], result["excluded"]) == (1, 1)
    assert Path(result["raw_dir"]) == tmp_path / "raw" / "collect-0001"
    assert (Path(result["raw_dir"]) / "manifest.json").is_file()

    (job_dir / "cancel").touch()
    with pytest.raises(JobCancelled):
        run_collect_job(ctx)


def test_api_returns_202_and_records_602_once(api):
    client, factory = api
    # 작업 프로세스가 인터넷에 나가지 않게, 접속 전에 빠지는 항목만 넣는다
    response = client.post("/api/v1/collection-jobs", headers=KEY, json={"sources": [
        source("no license", license_name="unknown"),
        source("plain http", url="http://example.org/a.pdf"),
    ]})
    assert response.status_code == 202
    data = response.json()["data"]
    assert data["job_id"] == "collect-0001" and data["status"] in ("QUEUED", "RUNNING")

    deadline = time.monotonic() + 60
    while True:
        runner_module.get_runner().poll()
        job = client.get("/api/v1/jobs/collect-0001", headers=KEY).json()["data"]
        if job["status"] not in ("QUEUED", "RUNNING"):
            break
        assert time.monotonic() < deadline, "job did not finish"
        time.sleep(0.1)

    assert job["status"] == "SUCCEEDED"
    assert (job["result"]["collected"], job["result"]["excluded"]) == (0, 2)
    with factory() as session:
        finalize_collection(session, session.get(RegJob, "collect-0001"))  # 다시 불려도 늘지 않는다
        faults = session.scalars(select(RegFault).order_by(RegFault.fault_id)).all()
    assert [(f.code, f.module, f.job_id) for f in faults] == [
        (int(Code.COLLECTION_FAILED), "collect", "collect-0001")] * 2
    assert faults[0].message == "source 1 (no license): unclear license"


@pytest.mark.parametrize("body", [
    {}, {"sources": []}, {"sources": [{"name": "a", "url": URL}]}, {"sources": [source(name="")]},
])
def test_api_rejects_bad_input(api, body):
    client, factory = api
    response = client.post("/api/v1/collection-jobs", headers=KEY, json=body)
    assert response.status_code == 400
    assert response.json()["result_code"] == 603
    with factory() as session:
        assert session.scalars(select(RegJob)).all() == []
