"""데이터 재수집 작업 핸들러 (7.4.6). 작업 실행기가 별도 프로세스에서 부른다: modules.collect.job:run_collect_job

payload(학습서버 API가 만든다): sources[{name, url, license}], raw_root
받은 파일은 {raw_root}/{job_id}/ 에 둔다.
결과(7.4.25 result): collected(개수) · excluded(개수) · raw_dir · excluded_items[{index, name, reason}]
"""

from pathlib import Path

from modules.collect import collect_sources


def run_collect_job(ctx) -> dict:
    sources = ctx.payload["sources"]
    raw_dir = Path(ctx.payload["raw_root"]) / ctx.job_id

    def on_item(index: int) -> None:
        ctx.check_cancel()
        ctx.report(progress=index / len(sources))

    manifest = collect_sources(sources, raw_dir, on_item=on_item)
    return {
        "collected": len(manifest["collected"]),
        "excluded": len(manifest["excluded"]),
        "raw_dir": str(raw_dir),
        "excluded_items": manifest["excluded"],
    }
