from prometheus_client import Gauge
from src.api.healthz import check_es, check_milvus, check_neo4j

DEP_OK = Gauge("deps_ok","Dependency health",["dep"])

def update_deps_metrics():
    DEP_OK.labels("es").set(1 if check_es() else 0)
    DEP_OK.labels("milvus").set(1 if check_milvus() else 0)
    DEP_OK.labels("neo4j").set(1 if check_neo4j() else 0)
