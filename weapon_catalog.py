"""Filename-based, lossless weapon resources and per-user equipment intent."""
from dataclasses import dataclass, replace
from pathlib import Path

from app_identity import resource

from weapon_scheduler import SLOTS

USER_SLOTS = SLOTS[1:]


@dataclass(frozen=True)
class Weapon:
    identifier: str
    name: str
    template: Path

    @property
    def search_name(self):
        return {"Dual.png": "Dual Blade", "Katana.png": "kata", "Pumpkin.png": "pum"}.get(self.identifier, self.name)


def catalog(folder=None):
    folder = Path(folder) if folder is not None else resource("weapons")
    return tuple(Weapon(p.name, p.stem, p) for p in sorted(folder.iterdir(), key=lambda p: p.name.casefold())
                 if p.is_file() and p.suffix.lower() == ".png")


@dataclass(frozen=True)
class WeaponSetup:
    selected: tuple[str, ...] = ()
    threshold: float = .70
    lost_seconds: float = 1.
    respawn_seconds: float = 2.

    @property
    def slots(self):
        return USER_SLOTS[:len(self.selected)]

    @property
    def attack_slots(self):
        return SLOTS[:len(self.selected)+1]

    @classmethod
    def load(cls, data, identifiers=None):
        if not isinstance(data, dict):
            return cls()
        names = data.get("selected")
        names = names if isinstance(names, (list, tuple)) else ()
        ranks = data.get("priorities")
        if isinstance(ranks, (list, tuple)) and len(ranks) == len(names):
            # Ranked entries were the actual recovery loadout. Preserve their
            # membership when migrating the old list of owned weapons.
            names = [name for name, rank in zip(names, ranks)
                     if type(rank) is int and 1 <= rank <= len(USER_SLOTS)]
        names = tuple(dict.fromkeys(name for name in names if cls.valid_name(name)
                                    and (identifiers is None or name in identifiers)))
        setup = cls(names[:len(USER_SLOTS)])
        for field in ("threshold", "lost_seconds", "respawn_seconds"):
            try:
                setup = replace(setup, **{field: data.get(field)}).validate()
            except ValueError:
                # Older settings can contain null for timings and thresholds.
                pass
        return setup

    @staticmethod
    def valid_name(name):
        return isinstance(name, str) and Path(name).name == name and name.lower().endswith(".png")

    def validate(self):
        if (any(not self.valid_name(name) for name in self.selected)
                or len(set(self.selected)) != len(self.selected)):
            raise ValueError("사용 무기 목록을 확인하세요.")
        if len(self.selected) > len(USER_SLOTS):
            raise ValueError("추가 무기는 최대 8개까지 선택할 수 있습니다.")
        for label, value, maximum in (("매칭 임계값", self.threshold, 1), ("유실 지속 시간", self.lost_seconds, 30),
                                      ("부활 대기 시간", self.respawn_seconds, 60)):
            if type(value) not in (int, float) or not 0 < value <= maximum:
                raise ValueError(f"{label}은 0 초과 {maximum} 이하로 입력하세요.")
        return self

    def choose(self, identifier):
        names = (tuple(name for name in self.selected if name != identifier)
                 if identifier in self.selected else (*self.selected, identifier))
        return replace(self, selected=names).validate()

    def as_dict(self):
        return dict(selected=list(self.selected), threshold=self.threshold, lost_seconds=self.lost_seconds,
                    respawn_seconds=self.respawn_seconds)
