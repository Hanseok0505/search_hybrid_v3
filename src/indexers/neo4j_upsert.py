from neo4j import GraphDatabase
from src.common.config import env

def upsert_project_and_docs(project: dict, docs: list[dict]):
    drv = GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))
    with drv.session() as s:
        s.run("MERGE (p:Project {project_id:$pid}) SET p += $props", pid=project["project_id"], props=project)
        for d in docs:
            props = {k:d[k] for k in d if k not in ("body","pre_chunks")}
            props["tenant_id"] = project.get("tenant_id", props.get("tenant_id"))
            s.run(
                "MERGE (x:Document {tenant_id:$tid, doc_id:$doc}) SET x += $props",
                tid=props["tenant_id"], doc=d["doc_id"], props=props
            )
            s.run(
                "MATCH (p:Project {project_id:$pid}), (x:Document {tenant_id:$tid, doc_id:$doc}) MERGE (p)-[:HAS_DOCUMENT]->(x)",
                pid=project["project_id"], tid=props["tenant_id"], doc=d["doc_id"]
            )
    drv.close()
