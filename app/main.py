from datetime import date, datetime, timedelta
from pathlib import Path
import secrets
import random
import threading
import socket
import asyncio
import time

from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import create_engine, String, Integer, ForeignKey, Date, DateTime, Boolean, inspect, text, or_
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
DATABASE_URL = f"sqlite:///{PROJECT_DIR / 'padel_manager.db'}"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

class Base(DeclarativeBase):
    pass

class Tournament(Base):
    __tablename__ = "tournaments"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(20), default="Outro")
    event_date: Mapped[date] = mapped_column(Date, default=date.today)
    courts: Mapped[int] = mapped_column(Integer)
    public_token: Mapped[str] = mapped_column(String(40), unique=True, default=lambda: secrets.token_urlsafe(12))
    status: Mapped[str] = mapped_column(String(20), default="Preparação")
    total_minutes: Mapped[int] = mapped_column(Integer, default=120)
    round_minutes: Mapped[int] = mapped_column(Integer, default=0)
    current_round: Mapped[int] = mapped_column(Integer, default=0)
    teams: Mapped[list["Team"]] = relationship(back_populates="tournament", cascade="all, delete-orphan")
    rounds: Mapped[list["TournamentRound"]] = relationship(back_populates="tournament", cascade="all, delete-orphan", order_by="TournamentRound.number")

class Team(Base):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    tournament_id: Mapped[int] = mapped_column(ForeignKey("tournaments.id"))
    tournament: Mapped[Tournament] = relationship(back_populates="teams")

class TournamentRound(Base):
    __tablename__ = "tournament_rounds"
    id: Mapped[int] = mapped_column(primary_key=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("tournaments.id"))
    number: Mapped[int] = mapped_column(Integer)
    duration_minutes: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="Por iniciar")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    remaining_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tournament: Mapped[Tournament] = relationship(back_populates="rounds")
    matches: Mapped[list["Match"]] = relationship(back_populates="round", cascade="all, delete-orphan", order_by="Match.court_number")

class Match(Base):
    __tablename__ = "matches"
    id: Mapped[int] = mapped_column(primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("tournament_rounds.id"))
    court_number: Mapped[int] = mapped_column(Integer)
    team_a_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    team_b_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    score_a: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score_b: Mapped[int | None] = mapped_column(Integer, nullable=True)
    round: Mapped[TournamentRound] = relationship(back_populates="matches")
    team_a: Mapped[Team] = relationship(foreign_keys=[team_a_id])
    team_b: Mapped[Team] = relationship(foreign_keys=[team_b_id])

class Player(Base):
    __tablename__ = "players"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    email: Mapped[str | None] = mapped_column(String(160), nullable=True)

Base.metadata.create_all(bind=engine)

# Migrações compatíveis com a base de dados já existente; não apaga torneios.
columns = {column["name"] for column in inspect(engine).get_columns("tournaments")}
with engine.begin() as connection:
    if "category" not in columns:
        connection.execute(text("ALTER TABLE tournaments ADD COLUMN category VARCHAR(20) NOT NULL DEFAULT 'Outro'"))
    if "event_date" not in columns:
        connection.execute(text("ALTER TABLE tournaments ADD COLUMN event_date DATE"))
        connection.execute(text("UPDATE tournaments SET event_date = CURRENT_DATE WHERE event_date IS NULL"))
    if "total_minutes" not in columns:
        connection.execute(text("ALTER TABLE tournaments ADD COLUMN total_minutes INTEGER NOT NULL DEFAULT 120"))
    if "round_minutes" not in columns:
        connection.execute(text("ALTER TABLE tournaments ADD COLUMN round_minutes INTEGER NOT NULL DEFAULT 0"))
    if "current_round" not in columns:
        connection.execute(text("ALTER TABLE tournaments ADD COLUMN current_round INTEGER NOT NULL DEFAULT 0"))

app = FastAPI(title="Padel Manager")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

# Notificações em tempo real: os espetadores só recebem uma atualização
# quando uma ação de gestão altera o Non Stop.
_public_revision_lock = threading.Lock()
_public_revisions: dict[int, int] = {}

def notify_public_update(tournament_id: int) -> None:
    with _public_revision_lock:
        _public_revisions[tournament_id] = _public_revisions.get(tournament_id, 0) + 1

@app.middleware("http")
async def notify_spectators_after_admin_change(request: Request, call_next):
    response = await call_next(request)
    if request.method == "POST" or request.url.path.endswith("/avancar-primeira-ronda"):
        parts = request.url.path.strip("/").split("/")
        tournament_id = None
        try:
            if len(parts) >= 2 and parts[0] == "torneios":
                tournament_id = int(parts[1])
            elif len(parts) >= 2 and parts[0] == "jogos":
                match_id = int(parts[1])
                with SessionLocal() as db:
                    match = db.get(Match, match_id)
                    if match:
                        tournament_id = match.round.tournament_id
        except (ValueError, TypeError):
            tournament_id = None
        if tournament_id is not None:
            notify_public_update(tournament_id)
    return response

def build_round_robin(team_ids: list[int]) -> list[list[tuple[int, int]]]:
    """Calendário todos-contra-todos: cada dupla defronta todas as outras uma única vez."""
    rotating = list(team_ids)
    if len(rotating) < 2 or len(rotating) % 2:
        raise ValueError("O calendário exige um número par de pelo menos duas equipas.")
    random.shuffle(rotating)
    schedule = []
    for _ in range(len(rotating) - 1):
        pairings = [(rotating[i], rotating[-(i + 1)]) for i in range(len(rotating) // 2)]
        schedule.append(pairings)
        rotating = [rotating[0], rotating[-1], *rotating[1:-1]]
    return schedule


def create_round_plan(tournament: Tournament, db) -> None:
    for old_round in list(tournament.rounds):
        db.delete(old_round)
    team_ids = [team.id for team in tournament.teams]
    schedule = build_round_robin(team_ids)
    # Há sempre uma pausa de 3 minutos entre rondas, mas não depois da última.
    transition_minutes = max(0, len(schedule) - 1) * 3
    available_play_minutes = max(0, tournament.total_minutes - transition_minutes)
    automatic_round_minutes = max(1, available_play_minutes // len(schedule))
    # round_minutes=0 significa cálculo automático; um valor positivo é um ajuste manual.
    effective_round_minutes = tournament.round_minutes if tournament.round_minutes > 0 else automatic_round_minutes
    for round_number, pairings in enumerate(schedule, start=1):
        round_obj = TournamentRound(number=round_number, duration_minutes=effective_round_minutes)
        round_obj.matches = [Match(court_number=court, team_a_id=a, team_b_id=b) for court, (a, b) in enumerate(pairings, start=1)]
        tournament.rounds.append(round_obj)
    tournament.current_round = 0


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    with SessionLocal() as db:
        all_tournaments = db.query(Tournament).all()
        recent = db.query(Tournament).order_by(Tournament.event_date.desc(), Tournament.id.desc()).limit(5).all()
        return templates.TemplateResponse("dashboard.html", {
            "request": request, "tournaments": all_tournaments, "recent": recent,
            "active_count": db.query(Tournament).filter(Tournament.status != "Concluído").count(),
            "completed_count": db.query(Tournament).filter(Tournament.status == "Concluído").count(),
            "player_count": db.query(Player).count(), "today": date.today().isoformat()
        })

@app.get("/non-stops", response_class=HTMLResponse)
def non_stops(request: Request):
    with SessionLocal() as db:
        tournaments = db.query(Tournament).filter(Tournament.status != "Concluído").order_by(Tournament.event_date.desc(), Tournament.id.desc()).all()
        players = db.query(Player).order_by(Player.name.asc()).all()
        return templates.TemplateResponse("non_stops.html", {"request": request, "tournaments": tournaments, "players": players, "today": date.today().isoformat()})

@app.post("/torneios")
def create_tournament(
    name: str = Form(...), category: str = Form("Masculinos"), event_date: date = Form(...),
    courts: int = Form(...), total_minutes: int = Form(120), round_minutes: int = Form(0), duration_mode: str = Form("automatic"), manual_round_minutes: int = Form(20), player_names: list[str] = Form(...),
):
    allowed_categories = {"Masculinos", "Femininos", "Mistos"}
    if category not in allowed_categories:
        raise HTTPException(400, "Categoria inválida.")
    if courts not in (2, 3, 4):
        raise HTTPException(400, "Escolhe entre 2, 3 ou 4 campos.")
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(400, "Indica o nome do torneio.")
    names = [value.strip() for value in player_names]
    if len(names) != courts * 4 or any(not value for value in names):
        raise HTTPException(400, f"Para {courts} campos são necessários {courts * 2} equipas com dois jogadores cada.")
    with SessionLocal() as db:
        if total_minutes not in (60, 90, 120, 150, 180):
            raise HTTPException(400, "Duração inválida.")
        if duration_mode not in ("automatic", "manual"):
            raise HTTPException(400, "Modo de duração inválido.")
        if duration_mode == "manual" and not 5 <= manual_round_minutes <= 120:
            raise HTTPException(400, "A duração manual de cada ronda deve estar entre 5 e 120 minutos.")
        selected_round_minutes = manual_round_minutes if duration_mode == "manual" else 0
        tournament = Tournament(name=clean_name, category=category, event_date=event_date, courts=courts, status="Preparação", total_minutes=total_minutes, round_minutes=selected_round_minutes)
        tournament.teams = [Team(name=f"{names[i]} / {names[i+1]}") for i in range(0, len(names), 2)]
        db.add(tournament)
        db.flush()
        create_round_plan(tournament, db)
        db.flush()
        tournament_id = tournament.id
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/plano", status_code=303)

@app.get("/torneios/{tournament_id}/plano", response_class=HTMLResponse)
def tournament_plan(request: Request, tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        return templates.TemplateResponse("tournament_plan.html", {"request": request, "tournament": tournament, "public_url": spectator_share_url(request, tournament.public_token)})


def tournament_standings(tournament: Tournament, db):
    # Consultar explicitamente os resultados guardados na BD evita depender
    # de relações ORM que possam estar desatualizadas após avançar de ronda.
    stats = {team.id: {"team": team, "wins": 0, "losses": 0, "for": 0, "against": 0} for team in tournament.teams}
    saved_matches = (
        db.query(Match)
        .join(TournamentRound, Match.round_id == TournamentRound.id)
        .filter(TournamentRound.tournament_id == tournament.id)
        .order_by(TournamentRound.number, Match.court_number)
        .all()
    )
    for match in saved_matches:
        if match.score_a is None or match.score_b is None:
            continue
        a, b = stats[match.team_a_id], stats[match.team_b_id]
        a["for"] += match.score_a
        a["against"] += match.score_b
        b["for"] += match.score_b
        b["against"] += match.score_a
        if match.score_a > match.score_b:
            a["wins"] += 1
            b["losses"] += 1
        else:
            b["wins"] += 1
            a["losses"] += 1

    ordered = []
    for wins in sorted({item["wins"] for item in stats.values()}, reverse=True):
        group = [item for item in stats.values() if item["wins"] == wins]
        if tournament.status == "Concluído" and len(group) == 2:
            left, right = group
            direct = [m for m in saved_matches if {m.team_a_id, m.team_b_id} == {left["team"].id, right["team"].id} and m.score_a is not None and m.score_b is not None]
            if len(direct) == 1:
                match = direct[0]
                winner_id = match.team_a_id if match.score_a > match.score_b else match.team_b_id
                group.sort(key=lambda item: item["team"].id != winner_id)
            else:
                group.sort(key=lambda x: (-(x["for"] - x["against"]), -x["for"], x["team"].name.casefold()))
        else:
            group.sort(key=lambda x: (-(x["for"] - x["against"]), -x["for"], x["team"].name.casefold()))
        ordered.extend(group)
    return ordered


@app.get("/torneios/{tournament_id}/controlo", response_class=HTMLResponse)
def tournament_control(request: Request, tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        current = next((r for r in tournament.rounds if r.number == tournament.current_round), None)
        remaining = None
        if current:
            if current.status == "Em curso" and current.started_at:
                remaining = max(0, (current.remaining_seconds or current.duration_minutes * 60) - int((datetime.now() - current.started_at).total_seconds()))
            else:
                remaining = current.remaining_seconds if current.remaining_seconds is not None else current.duration_minutes * 60
        return templates.TemplateResponse("tournament_control.html", {"request": request, "tournament": tournament, "current": current, "standings": tournament_standings(tournament, db), "remaining": remaining, "rounds": tournament.rounds})


@app.post("/jogos/{match_id}/resultado")
def save_match_result(match_id: int, score_a: int = Form(...), score_b: int = Form(...)):
    if score_a < 0 or score_b < 0 or score_a == score_b:
        raise HTTPException(400, "O resultado tem de ser válido e indicar obrigatoriamente um vencedor.")
    with SessionLocal() as db:
        match = db.get(Match, match_id)
        if not match:
            raise HTTPException(404, "Jogo não encontrado.")
        match.score_a, match.score_b = score_a, score_b
        tournament_id = match.round.tournament_id
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.api_route("/torneios/{tournament_id}/avancar-primeira-ronda", methods=["GET", "POST"])
def prepare_first_round(tournament_id: int):
    """Abre a primeira ronda sem iniciar o cronómetro."""
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        if tournament.current_round == 0 and tournament.rounds:
            tournament.current_round = 1
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.post("/torneios/{tournament_id}/iniciar-ronda")
def start_round(tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        if tournament.current_round == 0:
            tournament.current_round = 1
        current = next((r for r in tournament.rounds if r.number == tournament.current_round), None)
        if current and current.status != "Em curso":
            current.status = "Em curso"
            current.started_at = datetime.now()
            if current.remaining_seconds is None:
                current.remaining_seconds = current.duration_minutes * 60
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.post("/torneios/{tournament_id}/pausar-ronda")
def pause_round(tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        current = next((r for r in tournament.rounds if r.number == tournament.current_round), None)
        if current and current.status == "Em curso" and current.started_at:
            base = current.remaining_seconds if current.remaining_seconds is not None else current.duration_minutes * 60
            current.remaining_seconds = max(0, base - int((datetime.now() - current.started_at).total_seconds()))
            current.status = "Pausada"
            current.started_at = None
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.post("/torneios/{tournament_id}/proxima-ronda")
def next_round(tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        current = next((r for r in tournament.rounds if r.number == tournament.current_round), None)
        if current:
            # O utilizador pode terminar a ronda manualmente, mesmo sem cronómetro
            # ou com resultados ainda por registar. Os resultados podem ser corrigidos depois.
            current.status = "Concluída"
            current.started_at = None
        if tournament.current_round < len(tournament.rounds):
            tournament.current_round += 1
        if tournament.current_round >= len(tournament.rounds) and current and current.number == len(tournament.rounds):
            tournament.current_round = len(tournament.rounds) + 1
            tournament.status = "Concluído"
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.post("/torneios/{tournament_id}/reiniciar")
def reset_tournament(tournament_id: int):
    """Reinicia o Non Stop, mantendo as duplas e todas as configurações."""
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")

        for round_obj in tournament.rounds:
            round_obj.status = "Por iniciar"
            round_obj.started_at = None
            round_obj.paused_at = None
            round_obj.remaining_seconds = None
            for match in round_obj.matches:
                match.score_a = None
                match.score_b = None

        tournament.current_round = 0
        tournament.status = "Preparação"
        db.commit()

    return RedirectResponse(f"/torneios/{tournament_id}/plano", status_code=303)


@app.get("/torneios/{tournament_id}/editar", response_class=HTMLResponse)
def edit_tournament_page(request: Request, tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        players = db.query(Player).order_by(Player.name.asc()).all()
        player_names = []
        for team in tournament.teams:
            pair = [part.strip() for part in team.name.split(" / ", 1)]
            player_names.extend(pair if len(pair) == 2 else [team.name, ""])
        return templates.TemplateResponse("edit_tournament.html", {
            "request": request, "tournament": tournament, "players": players,
            "player_names": player_names, "today": date.today().isoformat()
        })

@app.post("/torneios/{tournament_id}/editar")
def update_tournament(
    tournament_id: int, name: str = Form(...), category: str = Form("Masculinos"),
    event_date: date = Form(...), courts: int = Form(...), total_minutes: int = Form(120), round_minutes: int = Form(0), duration_mode: str = Form("automatic"), manual_round_minutes: int = Form(20), player_names: list[str] = Form(...)
):
    allowed_categories = {"Masculinos", "Femininos", "Mistos"}
    if category not in allowed_categories:
        raise HTTPException(400, "Categoria inválida.")
    if courts not in (2, 3, 4):
        raise HTTPException(400, "Escolhe entre 2, 3 ou 4 campos.")
    clean_name = name.strip()
    names = [value.strip() for value in player_names]
    if not clean_name or len(names) != courts * 4 or any(not value for value in names):
        raise HTTPException(400, "Preenche o nome do torneio e os dois jogadores de todas as equipas.")
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        tournament.name, tournament.category = clean_name, category
        if total_minutes not in (60, 90, 120, 150, 180):
            raise HTTPException(400, "Duração inválida.")
        tournament.event_date, tournament.courts = event_date, courts
        if duration_mode not in ("automatic", "manual"):
            raise HTTPException(400, "Modo de duração inválido.")
        if duration_mode == "manual" and not 5 <= manual_round_minutes <= 120:
            raise HTTPException(400, "A duração manual de cada ronda deve estar entre 5 e 120 minutos.")
        selected_round_minutes = manual_round_minutes if duration_mode == "manual" else 0
        tournament.total_minutes, tournament.round_minutes = total_minutes, selected_round_minutes
        tournament.teams = [Team(name=f"{names[i]} / {names[i+1]}") for i in range(0, len(names), 2)]
        create_round_plan(tournament, db)
        destination = "/historico" if tournament.status == "Concluído" else f"/torneios/{tournament.id}/plano"
        db.commit()
    return RedirectResponse(destination, status_code=303)

@app.post("/torneios/{tournament_id}/voltar-ronda-atual")
def go_back_from_current_round(tournament_id: int):
    """Volta uma etapa: da ronda 1 ao planeamento, ou à ronda anterior, sem apagar resultados."""
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")

        current = next((r for r in tournament.rounds if r.number == tournament.current_round), None)
        if not current:
            return RedirectResponse(f"/torneios/{tournament_id}/plano", status_code=303)

        # Se o cronómetro estiver a correr, guarda o tempo restante antes de sair da ronda.
        if current.status == "Em curso" and current.started_at:
            base = current.remaining_seconds if current.remaining_seconds is not None else current.duration_minutes * 60
            current.remaining_seconds = max(0, base - int((datetime.now() - current.started_at).total_seconds()))
            current.started_at = None
            current.status = "Pausada"

        if current.number == 1:
            tournament.current_round = 0
            tournament.status = "Preparação"
            db.commit()
            return RedirectResponse(f"/torneios/{tournament_id}/plano", status_code=303)

        previous_round = next((r for r in tournament.rounds if r.number == current.number - 1), None)
        if previous_round is None:
            raise HTTPException(404, "Ronda anterior não encontrada.")

        tournament.current_round = previous_round.number
        tournament.status = "Em curso"
        previous_round.status = "Por iniciar"
        previous_round.started_at = None
        previous_round.paused_at = None
        if previous_round.remaining_seconds is None:
            previous_round.remaining_seconds = previous_round.duration_minutes * 60
        db.commit()

    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.post("/torneios/{tournament_id}/voltar-ronda/{round_number}")
def return_to_round(tournament_id: int, round_number: int):
    """Reabre uma ronda específica para corrigir resultados sem apagar dados."""
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        target_round = next((r for r in tournament.rounds if r.number == round_number), None)
        if not target_round:
            raise HTTPException(404, "Ronda não encontrada.")
        if round_number < 1 or round_number > len(tournament.rounds):
            raise HTTPException(400, "Número de ronda inválido.")
        tournament.current_round = round_number
        tournament.status = "Em curso"
        target_round.status = "Por iniciar"
        target_round.started_at = None
        target_round.paused_at = None
        if target_round.remaining_seconds is None:
            target_round.remaining_seconds = target_round.duration_minutes * 60
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.post("/torneios/{tournament_id}/voltar-ultima-ronda")
def return_to_last_round(tournament_id: int):
    """Reabre a última ronda para permitir confirmar ou corrigir resultados, sem os apagar."""
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        if not tournament.rounds:
            return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)
        last_round = max(tournament.rounds, key=lambda r: r.number)
        tournament.current_round = last_round.number
        tournament.status = "Em curso"
        last_round.status = "Por iniciar"
        last_round.started_at = None
        last_round.paused_at = None
        if last_round.remaining_seconds is None:
            last_round.remaining_seconds = last_round.duration_minutes * 60
        db.commit()
    return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)


@app.get("/torneios/{tournament_id}/classificacao-final", response_class=HTMLResponse)
def final_standings(request: Request, tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if not tournament:
            raise HTTPException(404, "Non Stop não encontrado.")
        if tournament.status != "Concluído":
            return RedirectResponse(f"/torneios/{tournament_id}/controlo", status_code=303)
        standings = tournament_standings(tournament, db)
        total_matches = db.query(Match).join(TournamentRound).filter(
            TournamentRound.tournament_id == tournament.id,
            Match.score_a.is_not(None), Match.score_b.is_not(None)
        ).count()
        total_wins = sum(item["wins"] for item in standings)
        champion = standings[0] if standings else None
        return templates.TemplateResponse("final_standings.html", {
            "request": request, "tournament": tournament, "standings": standings,
            "champion": champion, "total_matches": total_matches,
            "total_wins": total_wins, "rounds": tournament.rounds,
        })


@app.post("/torneios/{tournament_id}/eliminar")
def delete_tournament(tournament_id: int, return_to: str = Form("/non-stops")):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if tournament:
            db.delete(tournament)
            db.commit()
    destination = "/historico" if return_to == "/historico" else "/non-stops"
    return RedirectResponse(destination, status_code=303)

@app.post("/torneios/{tournament_id}/concluir")
def complete_tournament(tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if tournament:
            tournament.status = "Concluído"
            db.commit()
    return RedirectResponse("/non-stops", status_code=303)

@app.post("/torneios/{tournament_id}/reabrir")
def reopen_tournament(tournament_id: int):
    with SessionLocal() as db:
        tournament = db.get(Tournament, tournament_id)
        if tournament:
            # Reabrir mantém os resultados, mas repõe o percurso para ser possível
            # começar novamente na ronda 1 e avançar pelas rondas normalmente.
            tournament.status = "Preparação"
            tournament.current_round = 0
            for round_obj in tournament.rounds:
                round_obj.status = "Por iniciar"
                round_obj.started_at = None
                round_obj.paused_at = None
                round_obj.remaining_seconds = None
            db.commit()
    return RedirectResponse("/historico", status_code=303)

@app.get("/historico", response_class=HTMLResponse)
def history(request: Request):
    with SessionLocal() as db:
        tournaments = db.query(Tournament).filter(Tournament.status == "Concluído").order_by(Tournament.event_date.desc(), Tournament.id.desc()).all()
        return templates.TemplateResponse("history.html", {"request": request, "tournaments": tournaments})

@app.get("/jogadores", response_class=HTMLResponse)
def players(request: Request, q: str = ""):
    with SessionLocal() as db:
        query = db.query(Player)
        if q.strip():
            term = f"%{q.strip()}%"
            query = query.filter(or_(Player.name.ilike(term), Player.phone.ilike(term), Player.email.ilike(term)))
        player_list = query.order_by(Player.name.asc()).all()
        return templates.TemplateResponse("players.html", {"request": request, "players": player_list, "q": q, "editing": None})

@app.post("/jogadores")
def add_player(name: str = Form(...), phone: str = Form(""), email: str = Form("")):
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(400, "Indica o nome do jogador.")
    with SessionLocal() as db:
        existing = db.query(Player).filter(Player.name.ilike(clean_name)).first()
        if existing:
            raise HTTPException(400, "Este jogador já está registado.")
        db.add(Player(name=clean_name, phone=phone.strip() or None, email=email.strip() or None))
        db.commit()
    return RedirectResponse("/jogadores", status_code=303)

@app.get("/jogadores/{player_id}/editar", response_class=HTMLResponse)
def edit_player(request: Request, player_id: int):
    with SessionLocal() as db:
        editing = db.get(Player, player_id)
        if not editing:
            raise HTTPException(404, "Jogador não encontrado.")
        player_list = db.query(Player).order_by(Player.name.asc()).all()
        return templates.TemplateResponse("players.html", {"request": request, "players": player_list, "q": "", "editing": editing})

@app.post("/jogadores/{player_id}/editar")
def update_player(player_id: int, name: str = Form(...), phone: str = Form(""), email: str = Form("")):
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(400, "Indica o nome do jogador.")
    with SessionLocal() as db:
        player = db.get(Player, player_id)
        if not player:
            raise HTTPException(404, "Jogador não encontrado.")
        duplicate = db.query(Player).filter(Player.name.ilike(clean_name), Player.id != player_id).first()
        if duplicate:
            raise HTTPException(400, "Já existe um jogador com esse nome.")
        player.name, player.phone, player.email = clean_name, phone.strip() or None, email.strip() or None
        db.commit()
    return RedirectResponse("/jogadores", status_code=303)

@app.post("/jogadores/{player_id}/eliminar")
def delete_player(player_id: int):
    with SessionLocal() as db:
        player = db.get(Player, player_id)
        if player:
            db.delete(player)
            db.commit()
    return RedirectResponse("/jogadores", status_code=303)

def _public_tournament_data(tournament: Tournament, db) -> dict:
    current = next((r for r in tournament.rounds if r.number == tournament.current_round), None)
    remaining = None
    if current:
        if current.status == "Em curso" and current.started_at:
            remaining = max(0, (current.remaining_seconds or current.duration_minutes * 60) - int((datetime.now() - current.started_at).total_seconds()))
        else:
            remaining = current.remaining_seconds if current.remaining_seconds is not None else current.duration_minutes * 60
    standings = tournament_standings(tournament, db)
    return {
        "id": tournament.id, "name": tournament.name, "category": tournament.category,
        "event_date": tournament.event_date.strftime("%d/%m/%Y") if tournament.event_date else "",
        "courts": tournament.courts, "status": tournament.status,
        "current_round": tournament.current_round, "round_count": len(tournament.rounds),
        "current": None if not current else {"number": current.number, "status": current.status, "remaining": remaining or 0,
            "matches": [{"court": m.court_number, "team_a": m.team_a.name, "team_b": m.team_b.name, "score_a": m.score_a, "score_b": m.score_b} for m in current.matches]},
        "rounds": [{"number": r.number, "matches": [{"court": m.court_number, "team_a": m.team_a.name, "team_b": m.team_b.name, "score_a": m.score_a, "score_b": m.score_b} for m in r.matches]} for r in tournament.rounds],
        "standings": [{"position": i, "team": item["team"].name, "wins": item["wins"], "for": item["for"], "against": item["against"], "difference": item["for"] - item["against"]} for i, item in enumerate(standings, 1)],
    }

def spectator_share_url(request: Request, token: str) -> str:
    # O link deve usar o IP local do Mac para abrir também noutros dispositivos da rede.
    host_ip = None
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        host_ip = probe.getsockname()[0]
    except OSError:
        host_ip = request.url.hostname or "127.0.0.1"
    finally:
        probe.close()
    port = request.url.port or (443 if request.url.scheme == "https" else 8000)
    return f"{request.url.scheme}://{host_ip}:{port}/publico/{token}?tv=1"

@app.get("/publico/{token}", response_class=HTMLResponse)
def public_tournament(request: Request, token: str):
    with SessionLocal() as db:
        tournament = db.query(Tournament).filter_by(public_token=token).first()
        if not tournament:
            raise HTTPException(404, "Este link já não está disponível.")
        data = _public_tournament_data(tournament, db)
        revision = _public_revisions.get(tournament.id, 0)
        return templates.TemplateResponse("public.html", {"request": request, "data": data, "token": token, "revision": revision})

@app.get("/publico/{token}/dados")
def public_tournament_data(token: str):
    with SessionLocal() as db:
        tournament = db.query(Tournament).filter_by(public_token=token).first()
        if not tournament:
            raise HTTPException(404, "Este Non Stop já não está disponível.")
        return JSONResponse(_public_tournament_data(tournament, db))

@app.get("/publico/{token}/eventos")
def public_tournament_events(token: str, since: int = 0):
    with SessionLocal() as db:
        tournament = db.query(Tournament).filter_by(public_token=token).first()
        if not tournament:
            raise HTTPException(404, "Este Non Stop já não está disponível.")
        tournament_id = tournament.id

    async def event_stream():
        revision = since
        last_heartbeat = time.monotonic()
        while True:
            # Verifica apenas a revisão em memória; o espetador não faz pedidos
            # periódicos nem descarrega dados enquanto o administrador não altera nada.
            await asyncio.sleep(0.5)
            new_revision = _public_revisions.get(tournament_id, 0)
            if new_revision != revision:
                revision = new_revision
                yield f"data: {revision}\n\n"
                last_heartbeat = time.monotonic()
            elif time.monotonic() - last_heartbeat >= 25:
                yield ": keep-alive\n\n"
                last_heartbeat = time.monotonic()

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.get("/equipas", response_class=HTMLResponse)
def team_generator(request: Request):
    return templates.TemplateResponse("teams.html", {"request": request, "left_values": [""] * 8, "right_values": [""] * 8, "left_players": "", "right_players": "", "generated_teams": [], "leftovers": [], "error": None})

@app.post("/equipas/gerar", response_class=HTMLResponse)
def generate_teams(
    request: Request,
    left_1: str = Form(""), left_2: str = Form(""), left_3: str = Form(""), left_4: str = Form(""),
    left_5: str = Form(""), left_6: str = Form(""), left_7: str = Form(""), left_8: str = Form(""),
    right_1: str = Form(""), right_2: str = Form(""), right_3: str = Form(""), right_4: str = Form(""),
    right_5: str = Form(""), right_6: str = Form(""), right_7: str = Form(""), right_8: str = Form(""),
):
    left_values = [left_1, left_2, left_3, left_4, left_5, left_6, left_7, left_8]
    right_values = [right_1, right_2, right_3, right_4, right_5, right_6, right_7, right_8]
    left = [name.strip() for name in left_values if name.strip()]
    right = [name.strip() for name in right_values if name.strip()]
    error, generated_teams, leftovers = None, [], []
    if len(left) < 2 or len(right) < 2:
        error = "São necessários pelo menos 2 jogadores de cada lado para gerar equipas."
    elif len(left) != len(right):
        error = "Tens de introduzir o mesmo número de jogadores em ambos os lados."
    else:
        random.shuffle(left); random.shuffle(right)
        generated_teams = list(zip(left, right))
    return templates.TemplateResponse("teams.html", {"request": request, "left_values": left_values, "right_values": right_values, "left_players": "\n".join(left), "right_players": "\n".join(right), "generated_teams": generated_teams, "leftovers": leftovers, "error": error})
