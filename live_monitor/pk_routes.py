"""Local PK history queries, bounded exports and on-demand round details."""

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse


def register_pk_routes(app: FastAPI):
    @app.get("/api/pk/history")
    def pk_history(
        streamer_id: str | None = None,
        day: str | None = None,
        opponent: str = "",
        page: int = 1,
        page_size: int = 30,
        as_of: float | None = None,
    ):
        try:
            return app.state.monitor.pk.storage.history(
                streamer_id=streamer_id,
                day=day,
                opponent=opponent,
                page=page,
                page_size=page_size,
                as_of=as_of,
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

    @app.get("/api/pk/round")
    def pk_round(streamer_id: str, room_id: str, battle_id: str):
        store = app.state.monitor.pk.storage
        try:
            identity = store.identity(streamer_id)
        except ValueError as error:
            raise HTTPException(404, str(error)) from None
        record = store.get(identity["anchor_id"], room_id, battle_id)
        if record is None:
            raise HTTPException(404, "未找到PK记录")
        return record

    @app.get("/api/pk/anchors")
    def pk_anchors():
        with app.state.db.readers.snapshot() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT id,nickname,anchor_id FROM streamers WHERE anchor_id NOT IN ('','0') ORDER BY removed,sort_order,id"
                )
            ]

    @app.get("/api/pk/export")
    def pk_export(
        streamer_id: str | None = None,
        day: str | None = None,
        opponent: str = "",
        page: int = 1,
        as_of: float | None = None,
    ):
        # Explicit page export is bounded and uses exactly the displayed history scope.
        try:
            result = app.state.monitor.pk.storage.history(
                streamer_id=streamer_id,
                day=day,
                opponent=opponent,
                page=page,
                page_size=30,
                as_of=as_of,
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        import csv, io

        def generate():
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(
                [
                    "主播ID",
                    "房间ID",
                    "PK编号",
                    "开始时间(平台秒)",
                    "结束时间(平台秒)",
                    "状态",
                    "结果",
                    "本人精确积分",
                    "对手",
                    "起止均收到且无已知中断",
                    "个人终局分",
                    "贡献榜范围",
                ]
            )
            yield "\ufeff" + output.getvalue()
            output.seek(0)
            output.truncate(0)
            for r in result["items"]:
                names = " / ".join(
                    p.get("nickname", "")
                    for p in r["players"]
                    if p["anchor_id"] != r["anchor_id"]
                )
                if names.lstrip().startswith(("=", "+", "-", "@")) or names.startswith(
                    ("\t", "\r", "\n")
                ):
                    names = "'" + names
                sources = [
                    name
                    for field, name in [
                        ("has_observed_contribution_ranks", "过程快照"),
                        ("has_contribution_ranks", "结算已下发名次"),
                    ]
                    if r.get(field)
                ]
                writer.writerow(
                    [
                        r["anchor_id"],
                        r["room_id"],
                        r["battle_id"],
                        r.get("started_at"),
                        r.get("finished_at"),
                        r["state"],
                        r["result"],
                        r.get("own_score"),
                        names,
                        bool(
                            r.get("start_observed")
                            and r.get("finish_observed")
                            and not r.get("coverage_gap")
                        ),
                        "已确认" if r.get("own_score") is not None else "未确认",
                        "、".join(sources) or "未收到",
                    ]
                )
                yield output.getvalue()
                output.seek(0)
                output.truncate(0)

        return StreamingResponse(
            generate(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="pk-history-page.csv"'
            },
        )
