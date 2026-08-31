"""What the console sees of the taste graph.

⚠️ CONCEPTS AND COUNTS ONLY. No diner id, no wa_id, no order, no amount, no
date a person ate — §26's whole defence of the graph is that only derived
attributes ever move, and this is a second reader of the same rows. There is no
field on any model below that could carry an individual.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.taste import NodeType


class ConceptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    label: str
    node_type: NodeType


class DemandOut(BaseModel):
    concept: ConceptOut
    #: How many distinct diners of THIS restaurant hold this concept.
    #:
    #: ⚠️ ZERO WHEN SUPPRESSED, not the real number. Sending the true count with
    #: a "hide me" flag would put it in the browser, where anybody can read it —
    #: the floor has to hold on this side of the wire.
    diners: int
    avoiders: int
    #: Below the cohort floor: real, and deliberately not shown.
    suppressed: bool
    last_seen: datetime | None = None


class GapOut(BaseModel):
    concept: ConceptOut
    diners: int
    #: Available dishes on this menu carrying the concept. Zero is the gap.
    dishes: int
    suppressed: bool


class CellOut(BaseModel):
    concept: ConceptOut
    #: How strongly the DISH carries the concept, from `menu_item_taste_edges`.
    weight: float
    #: How many diners want it. Zero when suppressed or unwanted.
    diners: int


class DishOut(BaseModel):
    menu_item_id: int
    name: str
    cells: list[CellOut]


class PointOut(BaseModel):
    week: datetime
    diners: int


class SeriesOut(BaseModel):
    concept: ConceptOut
    points: list[PointOut]


class TasteAnalyticsOut(BaseModel):
    """The whole page in one response.

    ⚠️ ONE ROUND TRIP, because the four surfaces share the demand aggregate and
    computing it four times would be four identical grouped queries per page
    load. `enabled` is a field rather than a 404 so the console can say "not
    switched on" instead of rendering an error.
    """

    enabled: bool
    #: How many diners must stand behind a figure. Sent so the page can explain
    #: a suppressed row rather than showing a blank nobody can account for.
    min_cohort: int
    window_days: int

    #: Which concepts the grid gets columns for, in order.
    #:
    #: ⚠️ CHOSEN SERVER-SIDE, BY DEMAND. Ranking columns by how often a concept
    #: appears on the menu fills the grid with whatever the mapper tags
    #: everything with — a column of dots that tells nobody anything.
    grid: list[ConceptOut] = []

    gaps: list[GapOut] = []
    demand: list[DemandOut] = []
    dishes: list[DishOut] = []
    emerging: list[SeriesOut] = []
