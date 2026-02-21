from src.common.config import env

def check_es():
    from src.indexers.es_setup import es_client
    es_client().info()
    return True

def check_milvus():
    from pymilvus import connections, utility
    connections.connect(host=env("MILVUS_HOST"), port=env("MILVUS_PORT"))
    utility.list_collections()
    return True

def check_neo4j():
    from neo4j import GraphDatabase
    drv = GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))
    with drv.session() as s:
        s.run("RETURN 1").single()
    drv.close()
    return True
