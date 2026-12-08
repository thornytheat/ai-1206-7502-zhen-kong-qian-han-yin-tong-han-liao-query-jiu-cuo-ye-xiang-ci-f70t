"""Tarjan SCC cycle folding and length-normalized beam expansion with config-hash cache."""

from __future__ import annotations

import math
import re
from collections import defaultdict

from .contracts import (
    FoldedComponent,
    GraphCacheEntry,
    GraphExpansionResult,
    RewriteCandidate,
    SynEdge,
)

CANONICAL_CODE_RE = re.compile(r"^(?:BAg|BCuP|AgCuTi)-[0-9A-Za-z]+$")


def _canonical_sort_key(term: str, canonical_set: set[str]) -> tuple[int, int, str]:
    is_catalog = 0 if term in canonical_set else 1
    is_aws = 0 if CANONICAL_CODE_RE.match(term) else 1
    return (is_catalog, is_aws, term)


class FillerSynGraphService:
    """Folds cycles via Tarjan SCC into a DAG and runs length-normalized beam search."""

    def __init__(
        self,
        alloys: list[dict[str, object]],
        synonym_edges: list[dict[str, object]],
        config_hash: str = "bootstrap",
        length_alpha: float = 0.7,
    ) -> None:
        self._config_hash = config_hash
        self._length_alpha = length_alpha
        self._cache: dict[tuple[str, tuple[str, ...], int, int], GraphCacheEntry] = {}
        self._invalidation_count = 0
        self._canonical_set: set[str] = set()
        self._term_to_alloy: dict[str, str] = {}
        self._scc_by_term: dict[str, str] = {}
        self._components: dict[str, FoldedComponent] = {}
        self._dag_adj: dict[str, list[tuple[str, float]]] = {}
        self.rebuild_graph(alloys, synonym_edges, config_hash)

    def rebuild_graph(
        self,
        alloys: list[dict[str, object]],
        synonym_edges: list[dict[str, object]],
        config_hash: str,
    ) -> None:
        self._config_hash = config_hash
        self._cache.clear()
        self._canonical_set = set()
        self._term_to_alloy = {}

        nodes: set[str] = set()
        edges: list[SynEdge] = []

        for alloy in alloys:
            aid = str(alloy["alloy_id"])
            self._canonical_set.add(aid)
            self._term_to_alloy[aid.lower()] = aid
            nodes.add(aid)
            gb = str(alloy.get("gb_code", "")).strip()
            if gb:
                nodes.add(gb)
                self._term_to_alloy[gb.lower()] = aid
                edges.append(SynEdge(src=gb, dst=aid, weight=0.97))
                edges.append(SynEdge(src=aid, dst=gb, weight=0.95))
            for alias in alloy.get("aliases", []):
                alias_str = str(alias).strip()
                if alias_str:
                    nodes.add(alias_str)
                    self._term_to_alloy[alias_str.lower()] = aid
                    edges.append(SynEdge(src=alias_str, dst=aid, weight=0.94))

        for raw_edge in synonym_edges:
            edge = SynEdge(
                src=str(raw_edge["src"]).strip(),
                dst=str(raw_edge["dst"]).strip(),
                weight=float(raw_edge["weight"]),
            )
            edge.validate()
            nodes.add(edge.src)
            nodes.add(edge.dst)
            edges.append(edge)

        self._compile_tarjan_dag(nodes, edges)

    def _compile_tarjan_dag(self, nodes: set[str], edges: list[SynEdge]) -> None:
        adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
        self_loops: set[str] = set()
        for edge in edges:
            if edge.src == edge.dst:
                self_loops.add(edge.src)
            else:
                adj[edge.src].append((edge.dst, edge.weight))

        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        sccs: list[list[str]] = []

        def strongconnect(node: str) -> None:
            nonlocal index_counter
            indices[node] = index_counter
            lowlink[node] = index_counter
            index_counter += 1
            stack.append(node)
            on_stack.add(node)

            for nxt, _ in sorted(adj.get(node, ()), key=lambda item: item[0]):
                if nxt not in indices:
                    strongconnect(nxt)
                    lowlink[node] = min(lowlink[node], lowlink[nxt])
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])

            if lowlink[node] == indices[node]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == node:
                        break
                sccs.append(sorted(comp))

        for node in sorted(nodes):
            if node not in indices:
                strongconnect(node)

        self._scc_by_term = {}
        self._components = {}
        for idx, members in enumerate(sorted(sccs, key=lambda c: _canonical_sort_key(c[0], self._canonical_set))):
            rep = min(members, key=lambda t: _canonical_sort_key(t, self._canonical_set))
            scc_id = f"SCC-{idx:03d}"
            had_cycle = len(members) > 1 or any(m in self_loops for m in members)
            comp = FoldedComponent(
                scc_id=scc_id,
                representative=rep,
                members=tuple(members),
                had_cycle=had_cycle,
            )
            self._components[scc_id] = comp
            for m in members:
                self._scc_by_term[m] = scc_id

        condensed: dict[str, dict[str, float]] = defaultdict(dict)
        for edge in edges:
            s_id = self._scc_by_term[edge.src]
            d_id = self._scc_by_term[edge.dst]
            if s_id == d_id:
                continue
            prev = condensed[s_id].get(d_id, 0.0)
            if edge.weight > prev:
                condensed[s_id][d_id] = edge.weight

        self._dag_adj = {
            s_id: sorted(dst_map.items(), key=lambda item: (-item[1], item[0]))
            for s_id, dst_map in condensed.items()
        }

    def invalidate_by_config(self, new_config_hash: str) -> int:
        evicted = len(self._cache)
        self._cache.clear()
        self._config_hash = new_config_hash
        self._invalidation_count += 1
        return evicted

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def _resolve_canonical_alloy(self, term: str) -> str:
        if term in self._term_to_alloy:
            return self._term_to_alloy[term]
        low = term.lower()
        if low in self._term_to_alloy:
            return self._term_to_alloy[low]
        scc_id = self._scc_by_term.get(term)
        if scc_id:
            comp = self._components[scc_id]
            for m in comp.members:
                if m in self._canonical_set:
                    return m
                if m.lower() in self._term_to_alloy:
                    return self._term_to_alloy[m.lower()]
            return comp.representative
        return term

    def expand(
        self,
        terms: list[str],
        config_hash: str,
        beam_width: int = 5,
        max_hops: int = 3,
    ) -> GraphExpansionResult:
        cleaned_seeds = tuple(dict.fromkeys(t.strip() for t in terms if t.strip()))
        cache_key = (config_hash, cleaned_seeds, beam_width, max_hops)

        entry = self._cache.get(cache_key)
        if entry is not None and entry.config_hash == config_hash and self._config_hash == config_hash:
            entry.hits += 1
            cached = entry.result
            return GraphExpansionResult(
                config_hash=cached.config_hash,
                seed_terms=cached.seed_terms,
                folded_cycles=cached.folded_cycles,
                candidates=cached.candidates,
                equivalent_terms=cached.equivalent_terms,
                cache_hit=True,
            )

        if self._config_hash != config_hash:
            self._cache.clear()
            self._config_hash = config_hash

        matched_sccs: list[str] = []
        for seed in cleaned_seeds:
            if seed in self._scc_by_term:
                matched_sccs.append(self._scc_by_term[seed])
            else:
                for node in sorted(self._scc_by_term):
                    if node.lower() == seed.lower():
                        matched_sccs.append(self._scc_by_term[node])
                        break

        folded_cycles: list[FoldedComponent] = []
        seen_cycles: set[str] = set()
        beam: list[tuple[float, float, str, tuple[str, ...]]] = []

        for scc_id in dict.fromkeys(matched_sccs):
            comp = self._components[scc_id]
            if comp.had_cycle and scc_id not in seen_cycles:
                folded_cycles.append(comp)
                seen_cycles.add(scc_id)
            beam.append((0.0, 0.0, scc_id, (comp.representative,)))

        explored: dict[str, RewriteCandidate] = {}
        for _, raw_lp, scc_id, path in beam:
            comp = self._components[scc_id]
            for member in comp.members:
                canon = self._resolve_canonical_alloy(member)
                explored[member] = RewriteCandidate(
                    target_term=member,
                    canonical_alloy=canon,
                    raw_log_prob=raw_lp,
                    normalized_score=0.0,
                    hop_count=0,
                    path=path,
                )

        current_beam = beam
        for hop in range(1, max_hops + 1):
            next_beam: list[tuple[float, float, str, tuple[str, ...]]] = []
            for _, raw_lp, scc_id, path in current_beam:
                for nxt_scc, weight in self._dag_adj.get(scc_id, ()):
                    nxt_comp = self._components[nxt_scc]
                    if nxt_comp.representative in path:
                        continue
                    new_raw = raw_lp + math.log(max(weight, 1e-6))
                    norm_score = new_raw / ((hop + 1) ** self._length_alpha)
                    new_path = path + (nxt_comp.representative,)
                    next_beam.append((norm_score, new_raw, nxt_scc, new_path))
                    if nxt_comp.had_cycle and nxt_scc not in seen_cycles:
                        folded_cycles.append(nxt_comp)
                        seen_cycles.add(nxt_scc)
                    for member in nxt_comp.members:
                        canon = self._resolve_canonical_alloy(member)
                        prev = explored.get(member)
                        if prev is None or norm_score > prev.normalized_score:
                            explored[member] = RewriteCandidate(
                                target_term=member,
                                canonical_alloy=canon,
                                raw_log_prob=new_raw,
                                normalized_score=norm_score,
                                hop_count=hop,
                                path=new_path,
                            )
            if not next_beam:
                break
            next_beam.sort(key=lambda item: (-item[0], item[2]))
            current_beam = next_beam[:beam_width]

        ordered = tuple(
            sorted(
                explored.values(),
                key=lambda c: (-c.normalized_score, c.hop_count, c.target_term),
            )[: max(beam_width * 3, len(explored))]
        )
        equiv_terms = tuple(c.target_term for c in ordered)

        result = GraphExpansionResult(
            config_hash=config_hash,
            seed_terms=cleaned_seeds,
            folded_cycles=tuple(folded_cycles),
            candidates=ordered,
            equivalent_terms=equiv_terms,
            cache_hit=False,
        )
        self._cache[cache_key] = GraphCacheEntry(config_hash=config_hash, result=result, hits=1)
        return result
