"""Triage CLI (typer).

파이프라인: add → survey → eval → gate → decide → scaffold → log (DESIGN.md §1).
list/show만 구현, 나머지는 스텁 (Phase 1~3 로드맵에 따라 채운다).
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from pydantic import TypeAdapter, ValidationError

from . import config, db
from .models import ICLPaper

ICL_PAPERS = TypeAdapter(list[ICLPaper])

app = typer.Typer(
    name="triage",
    help="문헌 근거 기반 연구 아이디어 평가 파이프라인 (docs/DESIGN.md 참고)",
    no_args_is_help=True,
)


@app.command()
def add(
    text: str = typer.Argument(None, help="아이디어 자유 텍스트"),
    file: Path = typer.Option(
        None, "--file", exists=True, dir_okay=False, readable=True,
        help="아이디어가 담긴 md/txt 파일 (텍스트 인자 대신)",
    ),
    seed_papers: str = typer.Option(
        None, "--seed-papers", help='seed arXiv ID들 (쉼표 구분, 예: "2510.16234,2506.22026")'
    ),
    target: str = typer.Option(None, "--target", help='예: "SIA 포트폴리오", "총장배", "재미"'),
):
    """아이디어 등록: P1(strong)으로 3-요소 + 4-facet 구조화 후 draft 저장."""
    if (text is None) == (file is None):
        typer.echo("아이디어 텍스트 인자 또는 --file 중 정확히 하나를 지정하세요.", err=True)
        raise typer.Exit(code=1)
    raw_text = file.read_text(encoding="utf-8").strip() if file else text.strip()
    if not raw_text:
        typer.echo("입력이 비어 있습니다.", err=True)
        raise typer.Exit(code=1)

    from . import intake

    seed_list = [s.strip() for s in seed_papers.split(",") if s.strip()] if seed_papers else []
    conn = db.connect(config.db_path())
    try:
        typer.echo("P1 idea_structurer 호출 중...")
        idea_id, result, seeds = intake.add_idea(conn, raw_text, seed_list, target)
    finally:
        conn.close()

    typer.echo(f"아이디어 {idea_id} 등록됨 (draft).")
    if result.inferred:
        typer.echo("주의: 원문에 실험 계획이 없어 experiments는 LLM이 제안한 최소 검증 실험입니다.")
    if seeds:
        typer.echo(f"seed papers: {', '.join(seeds)}")
    typer.echo(f"확인: triage show {idea_id}")


@app.command()
def survey(
    idea_id: int = typer.Argument(..., help="아이디어 ID"),
    fixture: Path = typer.Option(
        None, "--fixture", exists=True, dir_okay=False,
        help="후보 수집(STEP 1)을 이 JSON 파일로 대체 (S2 없이 오프라인 검증)",
    ),
    run_async: bool = typer.Option(
        False, "--async", help="작업 큐에 등록하고 즉시 반환 (완료 시 Telegram 알림)"
    ),
):
    """문헌 서베이: 3소스 수집 → SPECTER-2 필터(N=40) → facet 재순위(top-10)."""
    from . import survey as survey_mod

    if run_async:
        from . import jobs

        params = {"fixture": str(fixture)} if fixture else {}
        job_id = jobs.enqueue("survey", idea_id, params)
        typer.echo(f"작업 {job_id} 등록됨 (survey idea#{idea_id}). 상태: triage jobs")
        return

    conn = db.connect(config.db_path())
    try:
        results = survey_mod.run_survey(conn, idea_id, fixture)
    finally:
        conn.close()

    typer.echo(f"{'RANK':>4}  {'SIM':>6}  TITLE")
    for paper, sim, rank in sorted(results, key=lambda t: (t[2] is None, t[2] or 0)):
        mark = f"#{rank}" if rank else "-"
        typer.echo(f"{mark:>4}  {sim:6.3f}  [{paper.year}] {paper.title}")
    typer.echo(f"\n아이디어 {idea_id} -> surveyed (top-{sum(1 for *_, r in results if r)} 확정)")


@app.command(name="eval")
def evaluate(
    idea_id: int = typer.Argument(..., help="아이디어 ID"),
    axis: str = typer.Option(
        ..., "--axis", help="soundness | contribution | novelty | feasibility"
    ),
    run_async: bool = typer.Option(
        False, "--async", help="작업 큐에 등록하고 즉시 반환 (완료 시 Telegram 알림)"
    ),
):
    """4축 평가. 현재 feasibility만 구현 (나머지는 S2 키 승인 후)."""
    from . import evaluate as eval_mod

    if axis not in eval_mod.AXES:
        typer.echo(f"알 수 없는 축: {axis} (허용: {', '.join(eval_mod.AXES)})", err=True)
        raise typer.Exit(code=1)
    if run_async:
        from . import jobs

        job_id = jobs.enqueue("eval", idea_id, {"axis": axis})
        typer.echo(f"작업 {job_id} 등록됨 (eval({axis}) idea#{idea_id}). 상태: triage jobs")
        return
    if axis not in eval_mod.EVAL_RUNNERS:
        typer.echo(f"[미구현] {axis} 축 — P6/P7 구현 후 활성화.")
        raise typer.Exit(code=1)

    conn = db.connect(config.db_path())
    try:
        typer.echo(f"{axis} 평가 실행 중...")
        result, summary = eval_mod.run_eval(conn, idea_id, axis)
    finally:
        conn.close()

    if axis == "feasibility":
        typer.echo("\nkill questions (채점 전 선행 생성):")
        for i, q in enumerate(result.kill_questions, 1):
            typer.echo(f"  {i}. {q}")
        s = result.scores
        typer.echo(
            f"\nscores: data_access={s.data_access} compute_fit={s.compute_fit} "
            f"time_fit={s.time_fit} dependency_risk={s.dependency_risk}"
        )
        typer.echo(f"feasibility 종합: {result.feasibility}/5")
        typer.echo(f"reasoning: {result.reasoning}")
        return

    if axis == "novelty":
        typer.echo(f"\nverdict: {result.verdict.value}")
        typer.echo(f"reasoning: {result.reasoning}")
        typer.echo(f"closest_papers: {result.closest_papers}")
        return

    # soundness/contribution 공통 출력 (그룹 = 방법 요소 또는 기여 차원)
    if axis == "soundness":
        groups = [(m, ("support", m.support), ("contradictions", m.contradictions))
                  for m in result.methods]
    else:
        groups = [(d, ("strengths", d.strengths), ("weaknesses", d.weaknesses))
                  for d in result.dimensions]
    for g, first, second in groups:
        typer.echo(f"\n### {g.name}")
        if axis == "contribution":
            typer.echo(f"  rationale: {g.rationale}")
        for label, claims in (first, second):
            typer.echo(f"  {label}:")
            if not claims:
                typer.echo("    (없음)")
            for c in claims:
                typer.echo(f"    - {c.claim} {c.paper_ids}")
        for sug in g.suggestions:
            typer.echo(f"  suggestion: {sug}")
    if axis == "soundness":
        typer.echo(f"\noverall_soundness: {result.overall_soundness}/5")
    typer.echo(f"summary: {result.summary}")
    typer.echo("\n인용 논문:")
    for ref in result.papers:
        typer.echo(f"  [{ref.index}] {ref.title}")


@app.command()
def gate(idea_id: int = typer.Argument(..., help="아이디어 ID")):
    """go/pivot/kill 권고 산출 (권고일 뿐 status 변경 없음, 확정은 decide로)."""
    from . import evaluate as eval_mod
    from . import gate as gate_mod

    conn = db.connect(config.db_path())
    try:
        idea = conn.execute("SELECT id, status FROM ideas WHERE id = ?", (idea_id,)).fetchone()
        if idea is None:
            typer.echo(f"아이디어 {idea_id}를 찾을 수 없습니다.", err=True)
            raise typer.Exit(code=1)
        summary = gate_mod.axes_summary(conn, idea_id)
        verdict, message = gate_mod.recommend(conn, idea_id)
    finally:
        conn.close()

    typer.echo(f"아이디어 {idea_id} (status: {idea['status']})\n")
    typer.echo(f"{'AXIS':<14} {'STATUS':<10} SUMMARY")
    for axis in eval_mod.AXES:
        s = summary[axis]
        typer.echo(f"{axis:<14} {('OK' if s else 'PENDING'):<10} {s or '미평가'}")

    typer.echo("")
    if verdict == "hold":
        typer.echo(message)
        raise typer.Exit(code=1)
    typer.echo(f"권고: {message}")
    if verdict in ("kill", "pivot", "go"):
        typer.echo(f"확정하려면: triage decide {idea_id} {verdict} --reason \"...\"")


@app.command()
def decide(
    idea_id: int = typer.Argument(..., help="아이디어 ID"),
    verdict: str = typer.Argument(..., help="go | pivot | kill"),
    reason: str = typer.Option(..., "--reason", help="판단 사유 (필수)"),
    force: bool = typer.Option(
        False, "--force", help="novelty/contribution 미평가 상태에서도 go 확정"
    ),
):
    """사람의 최종 판단을 기록하고 status를 바꾼다. kill이어도 모든 데이터 보존."""
    from . import gate as gate_mod

    conn = db.connect(config.db_path())
    try:
        old_status, new_status = gate_mod.apply_decision(conn, idea_id, verdict, reason, force)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1)
    except LookupError:
        typer.echo(f"아이디어 {idea_id}를 찾을 수 없습니다.", err=True)
        raise typer.Exit(code=1)
    except gate_mod.DecisionBlocked as e:
        typer.echo(
            f"경고: {'/'.join(e.missing)} 미평가 상태입니다. "
            "novelty 판정 없이 GO는 권장되지 않습니다 (retrieval 근거 부재).",
            err=True,
        )
        typer.echo("그래도 확정하려면 --force를 붙이세요.", err=True)
        raise typer.Exit(code=1)
    finally:
        conn.close()

    typer.echo(f"아이디어 {idea_id}: {old_status} -> {new_status} 확정 기록됨.")
    if verdict == "kill":
        typer.echo("kill이어도 아이디어·평가·논문 데이터는 모두 보존됩니다 (facet 재조합용).")


@app.command()
def scaffold(
    idea_id: int = typer.Argument(..., help="아이디어 ID (status=go 필수)"),
    notes: str = typer.Option(
        None, "--notes", help="toy 범위 추가 제약 (예: 이미지 10장, 조건 2개만)"
    ),
):
    """GO 확정된 아이디어의 실험 골격 생성 (experiments/<id>_<slug>/)."""
    from . import scaffold as scaffold_mod

    conn = db.connect(config.db_path())
    try:
        typer.echo("P9 scaffolder 호출 중 (strong)...")
        exp_dir = scaffold_mod.run_scaffold(conn, idea_id, notes)
    except scaffold_mod.ScaffoldError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1)
    finally:
        conn.close()

    typer.echo(f"실험 골격 생성됨: {exp_dir}")
    for f in sorted(p.name for p in exp_dir.iterdir()):
        typer.echo(f"  - {f}")
    typer.echo(f"실행: uv run python {exp_dir / 'baseline.py'}")
    typer.echo(f"기록: triage log {idea_id} --result \"...\" --verdict proceed|pivot|kill")


@app.command(name="log")
def log_result(
    idea_id: int = typer.Argument(..., help="아이디어 ID"),
    result: str = typer.Option(..., "--result", help="실험 결과 요약"),
    verdict: str = typer.Option(..., "--verdict", help="proceed | pivot | kill"),
):
    """실험 결과 기록. kill이어도 기록은 남긴다 (facet 재조합용)."""
    from . import scaffold as scaffold_mod

    conn = db.connect(config.db_path())
    try:
        status = scaffold_mod.log_result(conn, idea_id, result, verdict)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(code=1)
    finally:
        conn.close()
    typer.echo(f"실험 결과 기록됨 (verdict={verdict}, status={status}).")


@app.command(name="list")
def list_ideas(
    status: str = typer.Option(None, help="상태 필터 (draft|surveyed|evaluated|go|pivot|killed|done)"),
):
    """아이디어 목록 출력."""
    conn = db.connect(config.db_path())
    try:
        if status:
            rows = conn.execute(
                "SELECT id, status, target, raw_text, created_at FROM ideas "
                "WHERE status = ? ORDER BY id",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, status, target, raw_text, created_at FROM ideas ORDER BY id"
            ).fetchall()
    finally:
        conn.close()

    if not rows:
        typer.echo("아이디어가 없습니다. `triage add \"...\"` 로 등록하세요.")
        return

    typer.echo(f"{'ID':>4}  {'STATUS':<10} {'TARGET':<16} IDEA")
    for r in rows:
        snippet = r["raw_text"].replace("\n", " ")
        if len(snippet) > 60:
            snippet = snippet[:57] + "..."
        typer.echo(f"{r['id']:>4}  {r['status']:<10} {(r['target'] or '-'):<16} {snippet}")


@app.command()
def show(idea_id: int = typer.Argument(..., help="아이디어 ID")):
    """아이디어 상세 출력 (구조화 필드 + 최근 평가/결정 요약)."""
    conn = db.connect(config.db_path())
    try:
        idea = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
        if idea is None:
            typer.echo(f"아이디어 {idea_id}를 찾을 수 없습니다.", err=True)
            raise typer.Exit(code=1)
        typer.echo(json.dumps(dict(idea), ensure_ascii=False, indent=2))

        evals = conn.execute(
            "SELECT axis, model, created_at FROM evaluations WHERE idea_id = ? ORDER BY id",
            (idea_id,),
        ).fetchall()
        if evals:
            typer.echo("\n평가:")
            for e in evals:
                typer.echo(f"  - {e['axis']} ({e['model']}, {e['created_at']})")

        decisions = conn.execute(
            "SELECT verdict, reason, decided_at FROM decisions WHERE idea_id = ? ORDER BY id",
            (idea_id,),
        ).fetchall()
        if decisions:
            typer.echo("\n결정:")
            for d in decisions:
                typer.echo(f"  - {d['verdict']}: {d['reason']} ({d['decided_at']})")
    finally:
        conn.close()


@app.command(name="jobs")
def jobs_list(limit: int = typer.Option(20, "--limit", help="표시할 최근 작업 수")):
    """최근 작업 목록/상태 조회."""
    from . import jobs as jobs_mod

    conn = db.connect(config.db_path())
    try:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        typer.echo("작업이 없습니다. `triage survey <id> --async` 등으로 등록하세요.")
        return
    typer.echo(f"{'ID':>4}  {'IDEA':>4}  {'KIND':<18} {'STATUS':<8} {'CREATED':<20} ERROR")
    for r in rows:
        idea = r["idea_id"] if r["idea_id"] else "-"
        err = (r["error"] or "")[:40]
        typer.echo(
            f"{r['id']:>4}  {idea:>4}  {jobs_mod.kind_display(r):<18} "
            f"{r['status']:<8} {r['created_at']:<20} {err}"
        )


@app.command()
def worker(poll: int = typer.Option(3, "--poll", help="큐 폴링 주기(초)")):
    """APScheduler 상주 워커 — 큐를 폴링해 작업 소비 (Pi 배포용, Ctrl+C 종료)."""
    from . import jobs as jobs_mod

    jobs_mod.run_worker(poll)


# ---------------------------------------------------------------- novelty-examples

examples_app = typer.Typer(
    help="novelty 판정용 ICL 예시 관리. (idea, papers, class, reasoning) 풀세트 필수 "
    "— 부분 포함 예시는 성능을 깎는다 (INC Table 1)",
    no_args_is_help=True,
)
app.add_typer(examples_app, name="novelty-examples")


def _validate_example(papers_json: str, label: str, reasoning: str) -> str:
    """풀세트 검증. 정규화된 papers_json을 반환, 실패 시 typer.Exit."""
    if label not in ("novel", "not_novel"):
        typer.echo(f"label은 novel|not_novel 중 하나여야 합니다: {label}", err=True)
        raise typer.Exit(code=1)
    if not reasoning.strip():
        typer.echo("reasoning이 비어 있습니다 (풀세트 필수 — INC Table 1).", err=True)
        raise typer.Exit(code=1)
    try:
        papers = ICL_PAPERS.validate_json(papers_json)
    except ValidationError as e:
        typer.echo(f"papers JSON이 [{{title, abstract}}] 스키마에 맞지 않습니다:\n{e}", err=True)
        raise typer.Exit(code=1)
    if not papers:
        typer.echo("papers가 비어 있습니다 (풀세트 필수).", err=True)
        raise typer.Exit(code=1)
    return json.dumps([p.model_dump() for p in papers], ensure_ascii=False)


@examples_app.command("list")
def examples_list():
    """저장된 ICL 예시 목록."""
    conn = db.connect(config.db_path())
    try:
        rows = conn.execute(
            "SELECT id, idea_text, papers_json, label, reasoning FROM novelty_examples ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        typer.echo("예시가 없습니다. scripts/seed_icl.py 또는 novelty-examples add로 채우세요.")
        return
    typer.echo(f"{'ID':>4}  {'LABEL':<10} {'PAPERS':>6}  IDEA")
    for r in rows:
        n = len(json.loads(r["papers_json"]))
        snippet = r["idea_text"].replace("\n", " ")[:60]
        typer.echo(f"{r['id']:>4}  {r['label']:<10} {n:>6}  {snippet}")
    novel = sum(1 for r in rows if r["label"] == "novel")
    typer.echo(f"\n총 {len(rows)}개 (novel {novel} / not_novel {len(rows) - novel})")


@examples_app.command("add")
def examples_add(
    idea_text: str = typer.Option(..., "--idea-text", help="아이디어 텍스트"),
    papers: str = typer.Option(
        ..., "--papers", help='JSON [{"title","abstract"}] 문자열 또는 @파일경로'
    ),
    label: str = typer.Option(..., "--label", help="novel | not_novel"),
    reasoning: str = typer.Option(..., "--reasoning", help="판정 근거"),
):
    """ICL 예시 수동 추가 (풀세트 검증)."""
    if papers.startswith("@"):
        papers = Path(papers[1:]).read_text(encoding="utf-8")
    papers_json = _validate_example(papers, label, reasoning)
    conn = db.connect(config.db_path())
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO novelty_examples (idea_text, papers_json, label, reasoning) "
                "VALUES (?, ?, ?, ?)",
                (idea_text, papers_json, label, reasoning),
            )
    finally:
        conn.close()
    typer.echo(f"예시 {cur.lastrowid} 추가됨 ({label}).")


@examples_app.command("remove")
def examples_remove(example_id: int = typer.Argument(..., help="예시 ID")):
    """ICL 예시 삭제."""
    conn = db.connect(config.db_path())
    try:
        with conn:
            cur = conn.execute("DELETE FROM novelty_examples WHERE id = ?", (example_id,))
    finally:
        conn.close()
    if cur.rowcount == 0:
        typer.echo(f"예시 {example_id} 없음.", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"예시 {example_id} 삭제됨.")


@examples_app.command("promote")
def examples_promote(
    eval_id: int = typer.Argument(..., help="novelty 평가(evaluations) ID"),
    label: str = typer.Option(..., "--label", help="내 최종 판정: novel | not_novel"),
    reasoning: str = typer.Option(..., "--reasoning", help="내 판정 근거"),
):
    """내 novelty 판정 사례를 ICL 예시로 승격 — 판정 이력이 쌓이면 내 기준의 판정기가 된다."""
    conn = db.connect(config.db_path())
    try:
        ev = conn.execute("SELECT * FROM evaluations WHERE id = ?", (eval_id,)).fetchone()
        if ev is None:
            typer.echo(f"평가 {eval_id} 없음.", err=True)
            raise typer.Exit(code=1)
        if ev["axis"] != "novelty":
            typer.echo(f"평가 {eval_id}의 axis가 novelty가 아닙니다: {ev['axis']}", err=True)
            raise typer.Exit(code=1)

        idea = conn.execute("SELECT * FROM ideas WHERE id = ?", (ev["idea_id"],)).fetchone()
        parts = [idea[k] for k in ("problem", "methods", "experiments") if idea[k]]
        idea_text = " ".join(parts) if parts else idea["raw_text"]

        paper_rows = conn.execute(
            """
            SELECT p.title, p.abstract FROM idea_papers ip
            JOIN papers p ON p.id = ip.paper_id
            WHERE ip.idea_id = ? AND ip.facet_rank IS NOT NULL
            ORDER BY ip.facet_rank
            """,
            (ev["idea_id"],),
        ).fetchall()
        if not paper_rows:
            typer.echo(
                "top-k 논문이 없습니다 (survey 미실행?). 풀세트가 안 되므로 승격 불가.", err=True
            )
            raise typer.Exit(code=1)
        papers_json = _validate_example(
            json.dumps([dict(r) for r in paper_rows], ensure_ascii=False), label, reasoning
        )

        with conn:
            cur = conn.execute(
                "INSERT INTO novelty_examples (idea_text, papers_json, label, reasoning) "
                "VALUES (?, ?, ?, ?)",
                (idea_text, papers_json, label, reasoning),
            )
    finally:
        conn.close()
    typer.echo(
        f"평가 {eval_id} -> 예시 {cur.lastrowid} 승격됨 ({label}, 논문 {len(paper_rows)}편)."
    )


if __name__ == "__main__":
    app()
