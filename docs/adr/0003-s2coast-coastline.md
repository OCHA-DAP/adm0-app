# 3. Take the coastline from S2Coast-2023

## Status

Accepted. Supersedes 2.

## Context

Stage 08 clips land to the extended units, which ADR 2 takes from OSM land polygons under ODbL. FAO and the World Bank both want the S2Coast-2023 coastline, a 10 m Sentinel-2 product under CC-BY-4.0. FieldMaps builds it as a land source with World Polygons (CC0) where S2Coast has no tile, at the antimeridian, over the Caspian and along the stretches S2Coast takes from OSM, so it holds no ODbL geometry.

That land file is dissolved per 10° block. Measured on the 2026-12-16 build: 777,153 polygons, 2,914 of them on a block line, forming 718 landmasses that span several blocks. The largest (Africa and Eurasia, 381 pieces, 10.5M vertices) dissolves to one valid polygon in 12 s with `ST_CoverageUnion_Agg`. The 774,965 merged polygons keep the source's total area to 1e-4 deg², and none is invalid. At the Minerva Reefs, which OSM land carries as reefs, S2Coast takes World Polygons: a ring matching North Minerva (8.71 km² against OSM's 8.55 km²), and at South Minerva a rough strip of 39.29 km² that only partly overlaps OSM's 11.06 km² reef.

## Decision

Prepare S2Coast land with the pieces that touch across a block line merged per landmass, and use it as stage 08's land. The clip rules of ADR 2 stay: whole to its only unit, cut by cells where several units have land, by inner point for islands with no UN Geodata land, and FieldMaps' cells as a check only.

## Consequences

The build outputs carry no OSM geometry. Each island is one polygon again, so the per-polygon rules hold. Coast override points sit on S2Coast land, and `checks.json` counts any that fall on none (`overrides_without_land`). South Minerva's override point lies on the World Polygons strip, so the whole strip goes to the Minerva Reefs entity.
