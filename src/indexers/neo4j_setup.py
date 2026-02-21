from neo4j import GraphDatabase
from src.common.config import env

def main():
    drv = GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))
    with drv.session() as s:
        cy = open("config/neo4j_constraints.cypher","r",encoding="utf-8").read()
        for stmt in [x.strip() for x in cy.split(";") if x.strip()]:
            s.run(stmt)
    drv.close()

if __name__ == "__main__":
    main()
