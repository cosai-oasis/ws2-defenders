# ADR-WS2-004: bubo: graph store and reasoning profile: an embedded Oxigraph store, with any reasoning materialized at build time

**Status:** Draft - Pending Review
**Date:** 2026-12-11
**Authors:** Eli Weed (Contributor), Jacob Langewisch (Contributor)

---

## Context

[ADR-WS2-001](001-bubo-graphrag-mcp.md) rejected a labelled-property graph as the store while
leaving that rejection "re-testable with evidence" here. This ADR records the graph store
bubo will use, defines its reasoning profile, and identifies conditions that would
require reconsidering the choice.

**Already built.** `src/bubo_graphrag/store.py` opens a pyoxigraph store: an embedded
SPARQL 1.1 engine that persists to one directory, `data/graph.db`. The build parses six
Turtle sources, about 33,600 lines, into six named graphs partitioned by provenance
(`ontology`, `publications`, `citations`, `maillist`, `website`, `calendar`), and every
query runs over their union. Everything above the store speaks SPARQL strings and plain
dicts through a five-member `GraphStore` protocol. A second backend, `RdflibStore`, holds
the same dataset in memory, and `tests/test_backend_portability.py` runs the whole query
suite against it. pySHACL, a dev dependency, validates each named graph alone
against `ontology/shapes/provenance.ttl`.

**Not built.** No CI: the repository has no workflow, so the tests above run only when
someone runs `pytest` by hand. No reasoning of any kind: no RDFS or OWL entailment at load or at query
time. Subclass questions are answered with SPARQL property paths (`a/rdfs:subClassOf*`).
The build drops the store directory and reloads every graph on each run; there is no
per-graph reload.

**Forces.** The server runs over stdio on a user's machine (ADR-WS2-001 D9), so a store
that needs a daemon, a port, a container or a JVM is an adoption cost on every launch.
Every tool query aggregates (`COUNT(DISTINCT …)` with `GROUP BY`, `OPTIONAL`, property
paths). Provenance partitioning needs native named graphs. Deciding whether two
records identify the same person requires human review (ADR-WS2-001 D5). The store must
not make that decision automatically.

**Sequencing.** ADR-WS2-001 D12 orders the tool surface (ADR-WS2-003) before this
decision, because the reasoning profile follows from which queries must work.
ADR-WS2-003 has not landed. This ADR is therefore scoped to the queries the server
already answers, and is re-checked against ADR-WS2-003 when it lands (Follow-up).

## Decision

### D1. pyoxigraph is the store

bubo's graph lives in an embedded pyoxigraph store, one directory written by the build
and opened read-only by the server through `get_store`. No daemon, port or JVM is
required to answer a question. Oxigraph's exclusive directory lock is accepted: one
process opens the store once.

### D2. Keep and test the GraphStore interface

The `GraphStore` protocol defines how the server, its tools and the query library read
from the store. `RdflibStore` remains a working
second backend, and the full query suite runs against both. A query that drifts into an
Oxigraph-specific dialect fails a test. The suite runs in CI once CI exists (Follow-up);
until then the guarantee holds only when someone runs it.

The interface covers reading only. The build loads the store through `load_store`,
which calls pyoxigraph directly. Replacing the store therefore requires a new backend
class, a load step for the new store if it persists, and a run of that suite. Nothing that reads the store
changes.

### D3. No reasoning at query time

Queries run over the stored triples, including any inferences materialized during the
build. No additional inference occurs at query time. Class hierarchy is traversed with
property paths in the query text.

#### D3a. Entailment, when needed, is materialized at build time into its own named graph

If a query needs inferred triples, the build computes them (OWL 2 RL with `owlrl`, or an
equivalent) and loads the result into a dedicated named graph, `graph/entailed`. That
graph is provenance like any other: it can be dropped and rebuilt alone, and a query can
exclude it.

#### D3b. The ontology's class axioms are classified in CI, not in the store

The TBox is checked for consistency and its class hierarchy computed by a reasoner in CI
(ELK or HermiT). A class that becomes unsatisfiable fails the build.

#### D3c. No identity axioms on people or organizations

The ontology declares no `owl:sameAs`, `owl:FunctionalProperty`,
`owl:InverseFunctionalProperty` or `owl:hasKey` that reaches a person or an organization.
This extends ADR-WS2-001 D1, which already bars `owl:sameAs`.

Functional object properties, inverse-functional properties and keys can imply that
different identifiers refer to the same individual. Functional data properties constrain
data values and do not themselves merge individuals. The prohibition includes both kinds
of functional property. A CI check enforces it.

### D4. Address build and validation bottlenecks before replacing the store

If build or validation time becomes a problem, investigate those steps before replacing
Oxigraph.

- **Slow rebuilds:** reload one named graph at a time instead of dropping the store.
- **Slow validation:** compare pySHACL with the Apache Jena SHACL CLI using the same
  dataset and shapes. Adopt the CLI if the comparison supports the change. Its JVM would
  run in CI only, never at query time.

Neither change requires replacing the store.

### D5. A change in how bubo is used reopens this decision

Each of the following is a trigger for a new ADR that supersedes this one, not an
amendment:

| Trigger | Store it points to |
| --- | --- |
| Many concurrent readers over HTTP (bubo is hosted, ADR-WS2-005) | `oxigraph serve`, or Jena Fuseki |
| The graph is edited in place and must stay valid on every write | RDF4J with ShaclSail |
| Reasoning over live data at query time | GraphDB |

The `SERVICE`/`LOAD` refusal of ADR-WS2-001 D10 lives above the backend (`_QueryGuard`)
and carries to any of these unchanged.

## Alternatives Considered

- **RDFLib Memory store**: rejected as the default, retained as a second backend for
  portability testing (D2). It requires no server or dependencies beyond `rdflib`.
  However, it does not retain the dataset between runs, so each server launch must parse
  and load the Turtle sources again. pyoxigraph provides persistence without requiring
  a separate server.
- **RDFLib BerkeleyDB store**: rejected. It adds persistence to rdflib but keeps the same
  SPARQL engine, so the query cost is unchanged. It needs the Berkeley DB C library,
  licensed AGPL-3.0 by Oracle since version 6.0, and a compiled Python binding: a heavier
  install and a licence question for one benefit pyoxigraph already provides.
- **Corese**: rejected. A capable Java engine with SPARQL 1.1, SHACL and built-in RDFS and
  OWL RL entailment. Its distinguishing strength is query-time reasoning, which D3 does
  not need, and using it from Python means a bridge to a JVM on every launch. Its
  entailment and SHACL support remain candidates for the build-time step in D3a and D4.
- **GraphDB Free**: rejected. Its forward-chaining reasoning keeps inferences current as
  data changes, making it a candidate under D5 if reasoning over live data is required. Today it would add a JVM server process
  for reasoning bubo does not use, under a proprietary licence with limits on the free
  edition, for a tool that ADR-WS2-001 D9 defines as local and stdio.
- **Apache Jena Fuseki / TDB2**: rejected as the store, retained for two jobs. It is open
  source (Apache 2.0), persistent, mature, and its SHACL and inference are strong. But TDB2
  is embedded only from the JVM, and from Python it means running Fuseki as a server.
  Its SHACL CLI is the D4 fallback for validation, and Fuseki is a D5 candidate for
  hosting.
- **A labelled-property graph (Neo4j + n10s)**: ADR-WS2-001's rejection stands. No new
  evidence has arisen. Adopting it would mean rewriting the SPARQL query library in Cypher
  and losing native named graphs, on which the provenance partitioning depends.

## Consequences

### Positive

**1. Nothing to run but the server.** A user installs one Python package and starts the
server; the store is a directory. That keeps the adoption cost ADR-WS2-001 D9 was written
to keep low.

**2. Switching stores is cheap and checkable.** Because the interface is tested (D2), moving to
any store in D5 is a new backend class and its load step, validated by the existing
suite, not a rewrite.
The choice here is easy to reverse, which is why it can be made before ADR-WS2-003.

**3. Inferred facts carry provenance.** Putting entailments in their own named graph
(D3a) means a reader can always tell an asserted fact from an inferred one, and can drop
the inferences without touching the data. Reasoning that happens inside the store at
query time gives no such answer.

**4. Restrictions on automatic identity inference.** D3c restricts ontology axioms that
could cause a reasoner to identify separate person records as the same individual
without human review. This supports the attribution safeguards in ADR-WS2-001 D6.

### Negative

Query-time reasoning is unavailable: a question whose answer depends on an inference not
yet materialized returns nothing rather than an error. Materialized entailments go stale
until the next build. The exclusive lock means the build cannot write while a server has
the store open. D3c also excludes functional data properties involving people or
organizations, even though those constraints do not themselves infer identity. Such
constraints must instead be expressed through SHACL validation. The D4 fallback brings a JVM into CI.

### Follow-up

- **Set up CI** that runs the test suite on every pull request. D2's guarantee depends on
  it, and so do the checks in D3b, D3c and D4.
- Re-check D3 against the queries in **ADR-WS2-003** when it lands; amend here if a
  required query needs entailment.
- Per-graph reload in `load_store` (D4), before rebuild time becomes a problem.
- A CI check for the identity axioms barred by D3c.
- TBox classification in CI (D3b), once the ontology has class axioms worth classifying.
- **ADR-WS2-005** (hosting) is the first point at which D5 may fire.
