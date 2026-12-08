"""Estações de preparo: para onde cada item preparado vai (ex.: Cozinha, Café).

Os nomes são livres e editáveis. Produto sem estação definida usa a primeira estação ativa, então
quem tem uma cozinha só não precisa configurar nada.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models.entities import Product, Station

DEFAULT_STATIONS = ("Cozinha", "Café")
FALLBACK_NAME = "Cozinha"  # usado só quando a tabela ainda não foi populada (ex.: banco antigo em teste)


def ensure_default_stations(session: Session) -> None:
    if session.scalar(select(Station.id).limit(1)) is not None:
        return
    for position, name in enumerate(DEFAULT_STATIONS, start=1):
        session.add(Station(name=name, position=position))
    session.commit()


def active_stations(session: Session) -> list[Station]:
    return session.scalars(select(Station).where(Station.active.is_(True)).order_by(Station.position, Station.id)).all()


def station_names(session: Session) -> tuple[dict[int, str], str]:
    """({id: nome} das estações ativas, nome da estação padrão)."""
    stations = active_stations(session)
    names = {station.id: station.name for station in stations}
    return names, (stations[0].name if stations else FALLBACK_NAME)


def resolve_station_name(station_id: int | None, names: dict[int, str], default: str) -> str:
    return names.get(station_id, default) if station_id is not None else default


def add_station(session: Session, name: str) -> Station:
    name = name.strip()
    if not name:
        raise ValueError("Informe o nome da estação.")
    if session.scalar(select(Station.id).where(func.lower(Station.name) == name.lower())):
        raise ValueError("Já existe uma estação com esse nome.")
    position = (session.scalar(select(func.max(Station.position))) or 0) + 1
    station = Station(name=name, position=position)
    session.add(station)
    session.commit()
    return station


def rename_station(session: Session, station: Station, name: str) -> None:
    name = name.strip()
    if not name:
        raise ValueError("Informe o nome da estação.")
    clash = session.scalar(select(Station.id).where(func.lower(Station.name) == name.lower(), Station.id != station.id))
    if clash:
        raise ValueError("Já existe uma estação com esse nome.")
    station.name = name
    session.commit()


def set_station_active(session: Session, station: Station, active: bool) -> None:
    if not active and station.active:
        active_count = session.scalar(select(func.count(Station.id)).where(Station.active.is_(True))) or 0
        if active_count <= 1:
            raise ValueError("Mantenha ao menos uma estação ativa.")
    station.active = active
    session.commit()


def product_counts_by_station(session: Session) -> dict[int, int]:
    """{station_id: quantidade de produtos} em uma consulta (produtos sem estação ficam de fora)."""
    return dict(session.execute(
        select(Product.station_id, func.count(Product.id))
        .where(Product.station_id.is_not(None)).group_by(Product.station_id)
    ).all())
