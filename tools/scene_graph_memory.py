"""Versioned scene memory inspired by GraphGit (arXiv:2612.13192v1).

Edit a working graph, then commit it to check and record the resulting state.
Checkout restores a snapshot and moves the parent for the next commit. The
history keeps commits from both sides of a checkout.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from graphlib import CycleError, TopologicalSorter
from types import MappingProxyType
from typing import Any, Literal, TypedDict, get_args


EntityKind = Literal["object", "container", "surface", "gripper"]
RelationKind = Literal["on", "inside", "held_by", "occluded_by"]
Visibility = Literal["visible", "occluded", "unknown"]

_SCHEMA = "so101.scene_graph_memory.v1"
_MOVABLE = {"object", "container"}
_LOCATION_TARGETS = {
    "on": {"object", "container", "surface"},
    "inside": {"container"},
    "held_by": {"gripper"},
}


@dataclass(frozen=True, slots=True)
class Entity:
    kind: EntityKind
    observed: bool = True
    closed: bool = False
    visibility: Visibility = "visible"


@dataclass(frozen=True, order=True, slots=True)
class Relation:
    source: str
    kind: RelationKind
    target: str


class Violation(TypedDict):
    code: str
    message: str
    entities: list[str]


@dataclass(frozen=True, slots=True)
class SceneCommit:
    commit_id: str
    parent_id: str | None
    action: str
    note: str
    entities: Mapping[str, Entity]
    relations: tuple[Relation, ...]


class SceneGraphInvariantError(ValueError):
    def __init__(self, violations: list[Violation]) -> None:
        self.violations = violations
        super().__init__(". ".join(violation["message"] for violation in violations))


def _reachable(starts: Iterable[str], edges: Mapping[str, list[str]]) -> set[str]:
    pending = list(starts)
    seen: set[str] = set()
    while pending:
        entity_id = pending.pop()
        if entity_id in seen:
            continue
        seen.add(entity_id)
        pending.extend(edges.get(entity_id, ()))
    return seen


class SceneGraphMemory:
    """A graph of persistent identities with a checkable, editable working state."""

    def __init__(self) -> None:
        self._entities: dict[str, Entity] = {}
        self._relations: set[Relation] = set()
        self._commits: dict[str, SceneCommit] = {}
        self._head: str | None = None

    @property
    def head(self) -> str | None:
        return self._head

    @property
    def entities(self) -> Mapping[str, Entity]:
        """Read-only entity view with visibility derived from the current graph."""
        children = self._containment(reverse=True)
        hidden = _reachable(
            (child for entity_id, entity in self._entities.items()
             if entity.closed for child in children.get(entity_id, ())),
            children,
        )
        hidden.update(edge.source for edge in self._relations if edge.kind == "occluded_by")
        entities = {}
        for entity_id, entity in self._entities.items():
            visibility: Visibility = "occluded" if entity_id in hidden else (
                "visible" if entity.observed else "unknown"
            )
            entities[entity_id] = replace(entity, visibility=visibility)
        return MappingProxyType(entities)

    @property
    def relations(self) -> tuple[Relation, ...]:
        return tuple(sorted(self._relations))

    def add_entity(self, entity_id: str, kind: EntityKind, *, observed: bool = True,
                   closed: bool = False) -> None:
        if not isinstance(entity_id, str) or not entity_id or entity_id in self._entities:
            raise ValueError(f"Invalid or duplicate entity ID {entity_id!r}")
        if kind not in get_args(EntityKind):
            raise ValueError(f"Unknown entity kind {kind!r}")
        if type(observed) is not bool or type(closed) is not bool:
            raise ValueError("Observed and closed flags must be booleans")
        if closed and kind != "container":
            raise ValueError("Only a container can be closed")
        self._entities[entity_id] = Entity(kind, observed=observed, closed=closed)

    def remove_entity(self, entity_id: str) -> None:
        """Explicitly remove an entity and its incident edges after a confirmed departure."""
        del self._entities[entity_id]
        self._relations = {
            edge for edge in self._relations if entity_id not in (edge.source, edge.target)
        }

    def set_container_closed(self, entity_id: str, closed: bool) -> None:
        entity = self._entities[entity_id]
        if entity.kind != "container" or type(closed) is not bool:
            raise ValueError("Setting a lid requires a container and a boolean")
        self._entities[entity_id] = replace(entity, closed=closed)

    def add_relation(self, source: str, kind: RelationKind, target: str) -> None:
        source_kind = self._entities[source].kind
        target_kind = self._entities[target].kind
        if kind not in get_args(RelationKind):
            raise ValueError(f"Unknown relation kind {kind!r}")
        if kind in _LOCATION_TARGETS and (
            source_kind not in _MOVABLE or target_kind not in _LOCATION_TARGETS[kind]
        ):
            raise ValueError(f"Cannot relate {source_kind!r} to {target_kind!r} with {kind!r}")
        self._relations.add(Relation(source, kind, target))

    def remove_relation(self, source: str, kind: RelationKind, target: str) -> None:
        self._relations.remove(Relation(source, kind, target))

    def observe(self, visible_ids: Iterable[str]) -> None:
        """Record camera visibility for known IDs while retaining every entity and edge."""
        visible = set(visible_ids)
        self._entities = {
            entity_id: replace(entity, observed=entity_id in visible)
            for entity_id, entity in self._entities.items()
        }

    def _containment(self, *, reverse: bool = False) -> Mapping[str, list[str]]:
        edges = defaultdict(list)
        for edge in self.relations:
            if edge.kind == "inside":
                source, target = (edge.target, edge.source) if reverse else (edge.source, edge.target)
                edges[source].append(target)
        return edges

    def validate(self) -> list[Violation]:
        """Check the working graph and return structured violations in a stable order."""
        violations: list[Violation] = []
        locations = defaultdict(list)
        held = defaultdict(list)
        for edge in self.relations:
            if edge.kind in _LOCATION_TARGETS:
                locations[edge.source].append(edge)
            if edge.kind == "held_by":
                held[edge.target].append(edge.source)
        for entity_id, edges in locations.items():
            if len(edges) > 1:
                violations.append(Violation(
                    code="multiple_locations",
                    message=f"{entity_id!r} has multiple locations",
                    entities=[entity_id, *sorted({edge.target for edge in edges})],
                ))
        for gripper, items in sorted(held.items()):
            if len(items) > 1:
                violations.append(Violation(
                    code="gripper_capacity", message=f"{gripper!r} holds more than one entity",
                    entities=[gripper, *items],
                ))
        try:
            TopologicalSorter(self._containment()).prepare()
        except CycleError as exc:
            cycle = exc.args[1]
            violations.append(Violation(
                code="containment_cycle", message="Containment cycle through " + " -> ".join(cycle),
                entities=cycle,
            ))
        return violations

    def _pick_subject(self, action: str, entity_id: str) -> Violation | None:
        if action != "pick":
            raise ValueError(f"Unsupported checked action {action!r}")
        entity = self._entities.get(entity_id)
        if entity is None:
            return Violation(code="unknown_entity", message=f"Unknown entity {entity_id!r}",
                             entities=[entity_id])
        if entity.kind not in _MOVABLE:
            return Violation(code="not_pickable", message=f"Cannot pick {entity.kind} {entity_id!r}",
                             entities=[entity_id])
        return None

    def precondition_check(self, action: str, entity_id: str) -> list[Violation]:
        """Check whether the current graph permits a pick of a known entity."""
        subject = self._pick_subject(action, entity_id)
        if subject is not None:
            return [subject]
        violations = self.validate()
        parents = self._containment()
        containers = sorted(container for container in _reachable(parents.get(entity_id, ()), parents)
                            if self._entities[container].closed)
        if containers:
            violations.append(Violation(
                code="closed_container",
                message=f"Open {', '.join(containers)} before picking {entity_id!r}",
                entities=[entity_id, *containers],
            ))
        for edge in self.relations:
            if edge.source == entity_id and edge.kind == "occluded_by":
                violations.append(Violation(
                    code="occluded_pick", message=f"{entity_id!r} is occluded by {edge.target!r}",
                    entities=[entity_id, edge.target],
                ))
            if edge.source == entity_id and edge.kind == "held_by":
                violations.append(Violation(
                    code="already_held", message=f"{entity_id!r} is already held by {edge.target!r}",
                    entities=[entity_id, edge.target],
                ))
        return violations

    def postcondition_check(self, action: str, entity_id: str) -> list[Violation]:
        """Check that a pick has updated the graph to a valid held state."""
        subject = self._pick_subject(action, entity_id)
        if subject is not None:
            return [subject]
        violations = self.validate()
        if not any(edge.source == entity_id and edge.kind == "held_by" for edge in self._relations):
            violations.append(Violation(
                code="pick_not_confirmed", message=f"No gripper holds {entity_id!r}",
                entities=[entity_id],
            ))
        return violations

    def commit(self, action: str, note: str = "") -> str:
        """Check the working graph and append an immutable snapshot."""
        if not isinstance(action, str) or not isinstance(note, str):
            raise ValueError("Commit action and note must be strings")
        violations = self.validate()
        if violations:
            raise SceneGraphInvariantError(violations)
        commit_id = f"c{len(self._commits) + 1}"
        self._commits[commit_id] = SceneCommit(
            commit_id, self._head, action, note, self.entities, self.relations,
        )
        self._head = commit_id
        return commit_id

    def checkout(self, commit_id: str) -> SceneCommit:
        """Restore a commit, discarding working edits and keeping all snapshots."""
        snapshot = self._commits[commit_id]
        self._entities = dict(snapshot.entities)
        self._relations = set(snapshot.relations)
        self._head = commit_id
        return snapshot

    def history(self) -> tuple[SceneCommit, ...]:
        """Return every snapshot in creation order with its parent ID."""
        return tuple(self._commits.values())

    def diff(self, c1: str, c2: str) -> dict[str, Any]:
        """Return entity and relation changes when moving from c1 to c2."""
        before, after = self._commits[c1], self._commits[c2]
        old_ids, new_ids = before.entities.keys(), after.entities.keys()
        old_edges, new_edges = set(before.relations), set(after.relations)
        return {
            "added_entities": {key: asdict(after.entities[key]) for key in sorted(new_ids - old_ids)},
            "removed_entities": {key: asdict(before.entities[key]) for key in sorted(old_ids - new_ids)},
            "changed_entities": {
                key: {"before": asdict(before.entities[key]), "after": asdict(after.entities[key])}
                for key in sorted(old_ids & new_ids) if before.entities[key] != after.entities[key]
            },
            "added_relations": [asdict(edge) for edge in sorted(new_edges - old_edges)],
            "removed_relations": [asdict(edge) for edge in sorted(old_edges - new_edges)],
        }

    @staticmethod
    def _graph_dict(entities: Mapping[str, Entity], relations: Iterable[Relation]) -> dict[str, Any]:
        return {
            "entities": {key: asdict(value) for key, value in sorted(entities.items())},
            "relations": [asdict(edge) for edge in relations],
        }

    def to_dict(self) -> dict[str, Any]:
        """Export a detached JSON-ready working graph and its full commit history."""
        return {
            "schema": _SCHEMA,
            "head": self._head,
            **self._graph_dict(self.entities, self.relations),
            "commits": [
                {"commit_id": commit.commit_id, "parent_id": commit.parent_id,
                 "action": commit.action, "note": commit.note,
                 **self._graph_dict(commit.entities, commit.relations)}
                for commit in self.history()
            ],
        }

    def _load_graph(self, data: Mapping[str, Any]) -> None:
        self._entities.clear()
        self._relations.clear()
        for key, entity in data["entities"].items():
            self.add_entity(key, entity["kind"], observed=entity["observed"],
                            closed=entity["closed"])
        for edge in data["relations"]:
            self.add_relation(edge["source"], edge["kind"], edge["target"])
        for key, entity in self.entities.items():
            if data["entities"][key]["visibility"] != entity.visibility:
                raise ValueError(f"Visibility disagrees with graph evidence for {key!r}")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SceneGraphMemory:
        """Replay checked commits and restore the working graph, including draft edits."""
        if data.get("schema") != _SCHEMA:
            raise ValueError("Unsupported scene graph schema")
        graph = cls()
        for saved in data["commits"]:
            parent = saved["parent_id"]
            if parent is not None and parent not in graph._commits:
                raise ValueError(f"Unknown parent commit {parent!r}")
            graph._head = parent
            graph._load_graph(saved)
            if graph.commit(saved["action"], saved["note"]) != saved["commit_id"]:
                raise ValueError(f"Unexpected commit ID {saved['commit_id']!r}")
        head = data["head"]
        if head is not None and head not in graph._commits:
            raise ValueError(f"Unknown head commit {head!r}")
        graph._head = head
        graph._load_graph(data)
        return graph
