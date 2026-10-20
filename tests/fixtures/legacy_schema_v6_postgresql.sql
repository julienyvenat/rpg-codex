CREATE TABLE codex_reserved_id (
	id VARCHAR(200) NOT NULL, 
	deleted BOOLEAN NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE codex_schema_version (
	version SERIAL NOT NULL, 
	applied_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (version)
);
CREATE TABLE codex_universe (
	revision INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	id VARCHAR(200) NOT NULL, 
	owner_sub VARCHAR(200) NOT NULL, 
	edition_id VARCHAR(100) NOT NULL, 
	name JSON NOT NULL, 
	description JSON, 
	PRIMARY KEY (id), 
	CHECK (revision >= 1)
);
CREATE TABLE codex_archive_extension (
	universe_id VARCHAR NOT NULL, 
	resource_key VARCHAR(400) NOT NULL, 
	payload JSON NOT NULL, 
	PRIMARY KEY (universe_id, resource_key), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE TABLE codex_campaign_universe (
	campaign_ref VARCHAR(200) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (campaign_ref, universe_id), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE TABLE codex_document_segment (
	id VARCHAR(64) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	resource_id VARCHAR(200) NOT NULL, 
	field_path VARCHAR(300) NOT NULL, 
	lang VARCHAR NOT NULL, 
	revision INTEGER NOT NULL, 
	body_text VARCHAR NOT NULL, 
	embedding_model VARCHAR(100) NOT NULL, 
	embedding_dimension INTEGER NOT NULL, 
	embedding VECTOR, 
	PRIMARY KEY (id), 
	CHECK (revision >= 1), 
	CHECK (embedding_dimension >= 0), 
	CHECK (lang IN ('en','fr','und')), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id), 
	CONSTRAINT codex_embedding_dimension_allowed CHECK (embedding IS NULL OR vector_dims(embedding) = embedding_dimension)
);
CREATE INDEX ix_codex_document_segment_resource_id ON codex_document_segment (resource_id);
CREATE INDEX ix_codex_document_segment_universe_id ON codex_document_segment (universe_id);
CREATE TABLE codex_embedding_consent (
	universe_id VARCHAR NOT NULL, 
	external_allowed BOOLEAN NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (universe_id), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE TABLE codex_entity (
	revision INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	id VARCHAR(200) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	type VARCHAR NOT NULL, 
	name JSON NOT NULL, 
	body JSON, 
	visibility VARCHAR NOT NULL, 
	field_visibility JSON NOT NULL, 
	data JSON NOT NULL, 
	tags JSON NOT NULL, 
	sources JSON NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (universe_id, id), 
	CONSTRAINT codex_entity_type_allowed CHECK (type IN ('location','npc','faction','item','ability','lore','scenario','act','scene','encounter','clue')), 
	CHECK (visibility IN ('gm','players')), 
	CHECK (revision >= 1), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE INDEX ix_codex_entity_type ON codex_entity (type);
CREATE INDEX ix_codex_entity_universe_id ON codex_entity (universe_id);
CREATE TABLE codex_gm_grant (
	universe_id VARCHAR NOT NULL, 
	user_sub VARCHAR(200) NOT NULL, 
	can_edit BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (universe_id, user_sub), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE TABLE codex_index_job (
	id VARCHAR(64) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	resource_id VARCHAR(200) NOT NULL, 
	revision INTEGER NOT NULL, 
	operation VARCHAR NOT NULL, 
	state VARCHAR NOT NULL, 
	attempts INTEGER NOT NULL, 
	error_code VARCHAR, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (resource_id, revision), 
	CHECK (operation IN ('upsert','delete')), 
	CHECK (state IN ('queued','done','stale','error')), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE INDEX ix_codex_index_job_resource_id ON codex_index_job (resource_id);
CREATE INDEX ix_codex_index_job_universe_id ON codex_index_job (universe_id);
CREATE TABLE codex_service_grant (
	id VARCHAR(200) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	service_sub VARCHAR(200) NOT NULL, 
	campaign_ref VARCHAR(200) NOT NULL, 
	operations JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (universe_id, service_sub, campaign_ref), 
	UNIQUE (id), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE TABLE codex_relation (
	revision INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	id VARCHAR(200) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	source_id VARCHAR NOT NULL, 
	target_id VARCHAR NOT NULL, 
	kind VARCHAR NOT NULL, 
	visibility VARCHAR NOT NULL, 
	field_visibility JSON NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(universe_id, source_id) REFERENCES codex_entity (universe_id, id), 
	FOREIGN KEY(universe_id, target_id) REFERENCES codex_entity (universe_id, id), 
	UNIQUE (universe_id, kind, source_id, target_id), 
	CHECK (kind IN ('contains','member_of','located_in','knows','allied_with','opposed_to','related_to')), 
	CHECK (visibility IN ('gm','players')), 
	CHECK (source_id <> target_id), 
	CHECK (revision >= 1), 
	FOREIGN KEY(universe_id) REFERENCES codex_universe (id)
);
CREATE UNIQUE INDEX codex_one_location_parent ON codex_relation (target_id) WHERE kind = 'contains';
CREATE INDEX ix_codex_relation_universe_id ON codex_relation (universe_id);
CREATE TABLE codex_revelation (
	id VARCHAR(200) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	campaign_ref VARCHAR(200) NOT NULL, 
	resource_id VARCHAR(200) NOT NULL, 
	scope VARCHAR NOT NULL, 
	field_path VARCHAR NOT NULL, 
	revealed_by VARCHAR(200) NOT NULL, 
	revealed_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(campaign_ref, universe_id) REFERENCES codex_campaign_universe (campaign_ref, universe_id), 
	UNIQUE (campaign_ref, universe_id, resource_id, scope, field_path), 
	CHECK (scope IN ('presence','all_fields','field')), 
	CHECK ((scope = 'field' AND field_path <> '') OR (scope <> 'field' AND field_path = ''))
);
CREATE INDEX ix_codex_revelation_campaign_ref ON codex_revelation (campaign_ref);
CREATE INDEX ix_codex_revelation_resource_id ON codex_revelation (resource_id);
CREATE INDEX ix_codex_revelation_universe_id ON codex_revelation (universe_id);
CREATE TABLE codex_scenario_position (
	entity_id VARCHAR(200) NOT NULL, 
	universe_id VARCHAR NOT NULL, 
	parent_id VARCHAR(200) NOT NULL, 
	child_type VARCHAR NOT NULL, 
	position INTEGER NOT NULL, 
	PRIMARY KEY (entity_id), 
	FOREIGN KEY(universe_id, entity_id) REFERENCES codex_entity (universe_id, id), 
	FOREIGN KEY(universe_id, parent_id) REFERENCES codex_entity (universe_id, id), 
	UNIQUE (universe_id, parent_id, child_type, position), 
	CHECK (child_type IN ('act','scene','encounter','clue')), 
	CHECK (position >= 0)
);
CREATE INDEX ix_codex_scenario_position_parent_id ON codex_scenario_position (parent_id);
CREATE INDEX ix_codex_scenario_position_universe_id ON codex_scenario_position (universe_id);