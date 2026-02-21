CREATE CONSTRAINT doc_tenant_unique IF NOT EXISTS
FOR (d:Document) REQUIRE (d.tenant_id, d.doc_id) IS UNIQUE;

CREATE CONSTRAINT project_unique IF NOT EXISTS
FOR (p:Project) REQUIRE (p.project_id) IS UNIQUE;
