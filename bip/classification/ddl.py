"""Schema for the classification and unknown-discovery layer (migrations v30-v32).

Every statement is additive (`CREATE ... IF NOT EXISTS`); no existing table is altered.
The DDL lives here as text so the migration does not depend on package data files.
"""

from __future__ import annotations

V30_TAXONOMY = r"""
CREATE TABLE IF NOT EXISTS taxonomy_domains (
  id INTEGER PRIMARY KEY, code VARCHAR(32) NOT NULL UNIQUE, name VARCHAR(80) NOT NULL,
  description TEXT, status VARCHAR(12) NOT NULL DEFAULT 'active' CHECK (status IN ('active','deprecated')),
  created_at VARCHAR(32) NOT NULL, updated_at VARCHAR(32) NOT NULL);
CREATE TABLE IF NOT EXISTS taxonomy_labels (
  id INTEGER PRIMARY KEY,
  label_uid VARCHAR(40) NOT NULL UNIQUE,
  canonical_key VARCHAR(160) NOT NULL UNIQUE,
  slug VARCHAR(120) NOT NULL,
  domain_id INTEGER NOT NULL REFERENCES taxonomy_domains(id),
  parent_id INTEGER REFERENCES taxonomy_labels(id),
  path VARCHAR(400) NOT NULL,
  kind VARCHAR(16) NOT NULL DEFAULT 'concept' CHECK (kind IN ('concept','parameterized')),
  subject_kinds TEXT NOT NULL,
  chains TEXT NOT NULL,
  dimension VARCHAR(24),
  temporal_scope VARCHAR(32),
  name VARCHAR(160) NOT NULL,
  description TEXT,
  definition_json TEXT NOT NULL,
  origin VARCHAR(20) NOT NULL CHECK (origin IN ('seed_existing','curated','discovered','imported_external')),
  curation_status VARCHAR(28) NOT NULL CHECK (curation_status IN ('seed_existing','imported_pending_review','discovered_proposed','curated','rejected')),
  dataset_kind VARCHAR(16) NOT NULL DEFAULT 'production' CHECK (dataset_kind IN ('production','capacity_test')),
  lifecycle VARCHAR(16) NOT NULL CHECK (lifecycle IN ('draft','candidate','under_review','active','deprecated','merged','rejected','retired')),
  sensitive INTEGER NOT NULL DEFAULT 0,
  current_version INTEGER NOT NULL DEFAULT 1,
  merged_into_id INTEGER REFERENCES taxonomy_labels(id),
  first_seen_at VARCHAR(32), last_seen_at VARCHAR(32),
  created_at VARCHAR(32) NOT NULL, updated_at VARCHAR(32) NOT NULL);
CREATE INDEX IF NOT EXISTS ix_taxonomy_labels_domain_lifecycle ON taxonomy_labels(domain_id, lifecycle);
CREATE INDEX IF NOT EXISTS ix_taxonomy_labels_parent ON taxonomy_labels(parent_id);
CREATE INDEX IF NOT EXISTS ix_taxonomy_labels_path ON taxonomy_labels(path);
CREATE INDEX IF NOT EXISTS ix_taxonomy_labels_counts ON taxonomy_labels(dataset_kind, curation_status, lifecycle);
CREATE INDEX IF NOT EXISTS ix_taxonomy_labels_slug ON taxonomy_labels(slug);
CREATE TABLE IF NOT EXISTS taxonomy_label_versions (
  id INTEGER PRIMARY KEY, label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  version INTEGER NOT NULL, definition_json TEXT NOT NULL, name VARCHAR(160), description TEXT,
  parent_id INTEGER,
  change_kind VARCHAR(20) NOT NULL CHECK (change_kind IN ('created','definition_changed','renamed','moved','deprecated','merged','reactivated')),
  changed_by VARCHAR(80) NOT NULL, change_note TEXT, ruleset_hash VARCHAR(64), created_at VARCHAR(32) NOT NULL,
  UNIQUE(label_id, version));
CREATE TABLE IF NOT EXISTS taxonomy_concept_provenance (
  id INTEGER PRIMARY KEY, label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  source_kind VARCHAR(24) NOT NULL CHECK (source_kind IN ('bip_existing','analyst','external_taxonomy','standard','advisory','discovery_candidate')),
  source_name VARCHAR(80) NOT NULL, source_ref VARCHAR(300) NOT NULL DEFAULT '', source_license VARCHAR(80),
  imported_at VARCHAR(32),
  UNIQUE(label_id, source_name, source_ref));
CREATE INDEX IF NOT EXISTS ix_taxonomy_provenance_source ON taxonomy_concept_provenance(source_name, source_ref);
CREATE TABLE IF NOT EXISTS taxonomy_concept_parameter_slots (
  label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id), position INTEGER NOT NULL,
  param_name VARCHAR(40) NOT NULL, allowed_ref_kind VARCHAR(16),
  PRIMARY KEY(label_id, position));
CREATE TABLE IF NOT EXISTS taxonomy_label_synonyms (
  id INTEGER PRIMARY KEY, label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  synonym_norm VARCHAR(160) NOT NULL, synonym_raw VARCHAR(160) NOT NULL,
  language VARCHAR(8) NOT NULL DEFAULT 'en', source VARCHAR(60) NOT NULL, created_at VARCHAR(32) NOT NULL,
  UNIQUE(synonym_norm, source, label_id));
CREATE INDEX IF NOT EXISTS ix_taxonomy_synonyms_norm ON taxonomy_label_synonyms(synonym_norm);
CREATE INDEX IF NOT EXISTS ix_taxonomy_synonyms_label ON taxonomy_label_synonyms(label_id);
CREATE TABLE IF NOT EXISTS taxonomy_label_relations (
  from_label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  to_label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  relation VARCHAR(16) NOT NULL CHECK (relation IN ('implies','excludes','related','broader','narrower')),
  confidence FLOAT, source VARCHAR(60), created_at VARCHAR(32) NOT NULL,
  PRIMARY KEY(from_label_id, to_label_id, relation));
CREATE INDEX IF NOT EXISTS ix_taxonomy_relations_to ON taxonomy_label_relations(to_label_id, relation);
CREATE TABLE IF NOT EXISTS taxonomy_label_events (
  id INTEGER PRIMARY KEY, label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  event VARCHAR(16) NOT NULL CHECK (event IN ('proposed','submitted','approved','rejected','deprecated','merged','split','reopened','edited')),
  actor VARCHAR(80) NOT NULL, note TEXT, from_state VARCHAR(20), to_state VARCHAR(20), at VARCHAR(32) NOT NULL);
CREATE INDEX IF NOT EXISTS ix_taxonomy_events_label ON taxonomy_label_events(label_id, at);
"""

V31_ASSIGNMENTS = r"""
CREATE TABLE IF NOT EXISTS classification_subjects (
  id INTEGER PRIMARY KEY, chain VARCHAR(32) NOT NULL, subject_kind VARCHAR(16) NOT NULL,
  ref VARCHAR(200) NOT NULL, entity_id INTEGER REFERENCES entities(id),
  created_at VARCHAR(32) NOT NULL,
  UNIQUE(chain, subject_kind, ref));
CREATE INDEX IF NOT EXISTS ix_classification_subjects_ref ON classification_subjects(chain, ref);
CREATE TABLE IF NOT EXISTS classification_assignments (
  id INTEGER PRIMARY KEY,
  subject_id INTEGER NOT NULL,
  subject_table VARCHAR(24) NOT NULL CHECK (subject_table IN ('entities','classification_subjects')),
  label_id INTEGER NOT NULL REFERENCES taxonomy_labels(id),
  label_version INTEGER NOT NULL,
  chain VARCHAR(32) NOT NULL,
  dimension VARCHAR(24) NOT NULL,
  polarity INTEGER NOT NULL DEFAULT 1 CHECK (polarity IN (0,1)),
  confidence FLOAT,
  confidence_kind VARCHAR(16) NOT NULL CHECK (confidence_kind IN ('calibrated','heuristic','rule_based','external_claim','human')),
  evidence_class VARCHAR(20) NOT NULL CHECK (evidence_class IN ('onchain_observed','bip_derived','statistical','ml_prediction','external_claim','human_reviewed')),
  assertion VARCHAR(12) NOT NULL CHECK (assertion IN ('observed','inferred','claimed','confirmed','disputed')),
  status VARCHAR(12) NOT NULL CHECK (status IN ('proposed','active','superseded','retracted','expired','rejected')),
  review_status VARCHAR(16) NOT NULL DEFAULT 'unreviewed' CHECK (review_status IN ('unreviewed','accepted','rejected','needs_evidence')),
  valid_from VARCHAR(32) NOT NULL, valid_to VARCHAR(32),
  first_seen_at VARCHAR(32) NOT NULL, last_seen_at VARCHAR(32) NOT NULL,
  recorded_at VARCHAR(32) NOT NULL, superseded_at VARCHAR(32),
  ruleset_hash VARCHAR(64), model_ref VARCHAR(120), evidence_digest VARCHAR(64),
  supersedes_id INTEGER,
  parameter_digest VARCHAR(64) NOT NULL DEFAULT '',
  observation_count INTEGER NOT NULL DEFAULT 1,
  detail_json TEXT,
  UNIQUE(subject_table, subject_id, label_id, evidence_class, polarity, parameter_digest, valid_from));
CREATE INDEX IF NOT EXISTS ix_class_assign_subject ON classification_assignments(subject_table, subject_id, status, valid_to);
CREATE INDEX IF NOT EXISTS ix_class_assign_label ON classification_assignments(label_id, status, confidence);
CREATE INDEX IF NOT EXISTS ix_class_assign_chain_label ON classification_assignments(chain, label_id, status, confidence);
CREATE INDEX IF NOT EXISTS ix_class_assign_history ON classification_assignments(label_id, valid_from, valid_to);
CREATE INDEX IF NOT EXISTS ix_class_assign_evidence ON classification_assignments(evidence_class, assertion, review_status);
CREATE TABLE IF NOT EXISTS classification_assignment_parameters (
  assignment_id INTEGER NOT NULL REFERENCES classification_assignments(id),
  position INTEGER NOT NULL, param_name VARCHAR(40) NOT NULL,
  ref_chain VARCHAR(32), ref_kind VARCHAR(16), ref_value VARCHAR(200) NOT NULL,
  entity_id INTEGER REFERENCES entities(id),
  PRIMARY KEY(assignment_id, position));
CREATE INDEX IF NOT EXISTS ix_class_assign_params_ref ON classification_assignment_parameters(ref_chain, ref_kind, ref_value, param_name);
CREATE TABLE IF NOT EXISTS classification_assignment_sources (
  id INTEGER PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES classification_assignments(id),
  source_kind VARCHAR(20) NOT NULL CHECK (source_kind IN ('onchain','watchlist','contract_analysis','web_intel','project_docs','security_advisory','provider_intel','ml_model','analyst','discovery','bip_heuristic','bip_detector','bip_memory','wallet_labels','entity_labels')),
  source_name VARCHAR(120) NOT NULL, source_table VARCHAR(40) NOT NULL DEFAULT '', source_row_id INTEGER NOT NULL DEFAULT 0,
  external_ref VARCHAR(500), observed_at VARCHAR(32),
  UNIQUE(assignment_id, source_kind, source_name, source_table, source_row_id));
CREATE INDEX IF NOT EXISTS ix_class_assign_sources_name ON classification_assignment_sources(source_name);
CREATE TABLE IF NOT EXISTS classification_evidence (
  id INTEGER PRIMARY KEY, assignment_id INTEGER NOT NULL REFERENCES classification_assignments(id),
  evidence_kind VARCHAR(24) NOT NULL CHECK (evidence_kind IN ('transaction','signal','entity_fact','relationship','feature_snapshot','evidence_blob','web_intel_document','external_snapshot','url','wallet_label','classification','transfer','feature')),
  chain VARCHAR(32) NOT NULL DEFAULT '', ref VARCHAR(200) NOT NULL,
  evidence_blob_sha256 VARCHAR(64), detail_json TEXT,
  UNIQUE(assignment_id, evidence_kind, chain, ref));
CREATE INDEX IF NOT EXISTS ix_class_evidence_ref ON classification_evidence(evidence_kind, chain, ref);
CREATE TABLE IF NOT EXISTS classification_reviews (
  id INTEGER PRIMARY KEY,
  target_type VARCHAR(12) NOT NULL CHECK (target_type IN ('assignment','label','candidate')),
  target_id INTEGER NOT NULL, decision VARCHAR(20) NOT NULL, reviewer VARCHAR(80) NOT NULL,
  note TEXT, evidence_json TEXT, reviewed_at VARCHAR(32) NOT NULL);
CREATE INDEX IF NOT EXISTS ix_class_reviews_target ON classification_reviews(target_type, target_id);
CREATE TABLE IF NOT EXISTS entity_behaviour_summaries (
  id INTEGER PRIMARY KEY,
  subject_id INTEGER NOT NULL,
  subject_table VARCHAR(24) NOT NULL CHECK (subject_table IN ('entities','classification_subjects')),
  chain VARCHAR(32) NOT NULL, subject_kind VARCHAR(16) NOT NULL,
  window_kind VARCHAR(16) NOT NULL, window_start VARCHAR(32) NOT NULL DEFAULT '', window_end VARCHAR(32),
  feature_version VARCHAR(16) NOT NULL, summary_version INTEGER NOT NULL DEFAULT 1,
  features_json TEXT NOT NULL,
  signature TEXT NOT NULL,
  coverage_json TEXT, computed_at VARCHAR(32) NOT NULL, ruleset_hash VARCHAR(64),
  UNIQUE(subject_table, subject_id, window_kind, window_start, feature_version));
CREATE INDEX IF NOT EXISTS ix_behaviour_summaries_signature ON entity_behaviour_summaries(chain, signature);
CREATE INDEX IF NOT EXISTS ix_behaviour_summaries_subject ON entity_behaviour_summaries(subject_table, subject_id);
"""

V32_DISCOVERY = r"""
CREATE TABLE IF NOT EXISTS discovery_unknown_clusters (
  id INTEGER PRIMARY KEY, cluster_key VARCHAR(80) NOT NULL UNIQUE,
  chain VARCHAR(32) NOT NULL, subject_kind VARCHAR(16) NOT NULL,
  signature_centroid TEXT NOT NULL, method VARCHAR(40) NOT NULL, size INTEGER NOT NULL,
  recurrence INTEGER NOT NULL DEFAULT 1,
  mean_novelty FLOAT,
  status VARCHAR(20) NOT NULL CHECK (status IN ('open','candidate_created','dismissed','merged')),
  first_seen_at VARCHAR(32) NOT NULL, last_seen_at VARCHAR(32) NOT NULL);
CREATE INDEX IF NOT EXISTS ix_unknown_clusters_chain ON discovery_unknown_clusters(chain, subject_kind, status);
CREATE TABLE IF NOT EXISTS discovery_unknown_observations (
  id INTEGER PRIMARY KEY, chain VARCHAR(32) NOT NULL,
  subject_id INTEGER NOT NULL,
  subject_table VARCHAR(24) NOT NULL CHECK (subject_table IN ('entities','classification_subjects')),
  subject_kind VARCHAR(16) NOT NULL,
  signature TEXT NOT NULL, novelty_score FLOAT, novelty_model VARCHAR(60),
  reason VARCHAR(20) NOT NULL CHECK (reason IN ('no_rule_matched','low_confidence_all','ood_novelty','new_signature','contradiction')),
  reasons_json TEXT,
  window_kind VARCHAR(16) NOT NULL DEFAULT 'lifetime',
  observed_at VARCHAR(32) NOT NULL, first_seen_at VARCHAR(32) NOT NULL, last_seen_at VARCHAR(32) NOT NULL,
  occurrences INTEGER NOT NULL DEFAULT 1,
  status VARCHAR(12) NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved')),
  cluster_id INTEGER REFERENCES discovery_unknown_clusters(id),
  UNIQUE(chain, subject_table, subject_id, signature, window_kind));
CREATE INDEX IF NOT EXISTS ix_unknown_obs_signature ON discovery_unknown_observations(chain, signature);
CREATE INDEX IF NOT EXISTS ix_unknown_obs_cluster ON discovery_unknown_observations(cluster_id);
CREATE INDEX IF NOT EXISTS ix_unknown_obs_novelty ON discovery_unknown_observations(status, novelty_score);
CREATE TABLE IF NOT EXISTS discovery_label_candidates (
  id INTEGER PRIMARY KEY, candidate_uid VARCHAR(40) NOT NULL UNIQUE,
  cluster_id INTEGER REFERENCES discovery_unknown_clusters(id),
  proposed_key VARCHAR(160) NOT NULL,
  proposed_name VARCHAR(200) NOT NULL, proposed_parent_id INTEGER REFERENCES taxonomy_labels(id),
  proposed_definition_json TEXT NOT NULL,
  generator VARCHAR(16) NOT NULL CHECK (generator IN ('deterministic','llm','analyst')),
  generator_ref VARCHAR(120),
  nearest_label_id INTEGER REFERENCES taxonomy_labels(id), nearest_similarity FLOAT,
  overlap_fraction FLOAT, recommendation VARCHAR(32),
  support_entities INTEGER NOT NULL DEFAULT 0, support_transactions INTEGER NOT NULL DEFAULT 0,
  evidence_summary_json TEXT NOT NULL,
  status VARCHAR(16) NOT NULL CHECK (status IN ('proposed','under_review','approved','merged','rejected','needs_evidence')),
  promoted_label_id INTEGER REFERENCES taxonomy_labels(id),
  created_by VARCHAR(80) NOT NULL DEFAULT 'bip:unknown_discovery',
  created_at VARCHAR(32) NOT NULL, reviewed_at VARCHAR(32), updated_at VARCHAR(32) NOT NULL);
CREATE INDEX IF NOT EXISTS ix_label_candidates_status ON discovery_label_candidates(status, created_at);
CREATE TABLE IF NOT EXISTS classification_runs (
  id INTEGER PRIMARY KEY, kind VARCHAR(20) NOT NULL CHECK (kind IN ('refresh','reprocess')),
  ruleset_hash VARCHAR(64) NOT NULL, started_at VARCHAR(32) NOT NULL, finished_at VARCHAR(32),
  status VARCHAR(12) NOT NULL, stats_json TEXT);
"""

NEW_TABLES = (
    "taxonomy_domains",
    "taxonomy_labels",
    "taxonomy_label_versions",
    "taxonomy_concept_provenance",
    "taxonomy_concept_parameter_slots",
    "taxonomy_label_synonyms",
    "taxonomy_label_relations",
    "taxonomy_label_events",
    "classification_subjects",
    "classification_assignments",
    "classification_assignment_parameters",
    "classification_assignment_sources",
    "classification_evidence",
    "classification_reviews",
    "entity_behaviour_summaries",
    "discovery_unknown_clusters",
    "discovery_unknown_observations",
    "discovery_label_candidates",
    "classification_runs",
)


def statements(ddl: str) -> list[str]:
    return [s.strip() for s in ddl.split(";") if s.strip()]
