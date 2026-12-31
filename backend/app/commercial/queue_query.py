"""One SQL scope for the action page and its exact, pre-pagination totals."""

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

WORK_CTES = """
WITH scoped AS MATERIALIZED (
    SELECT c.id, c.contact_id, c.whatsapp_account_id AS account_id, c.created_at, c.unread_count
    FROM conversations c
    WHERE c.user_id = :owner
      AND (CAST(:account AS uuid) IS NULL OR c.whatsapp_account_id = :account)
      AND (CAST(:label AS uuid) IS NULL OR EXISTS (
          SELECT 1 FROM contact_labels l
          WHERE l.user_id = :owner AND l.contact_id = c.contact_id AND l.label_id = :label
      ))
),
fiches AS MATERIALIZED (
    SELECT s.id, s.contact_id, s.account_id, p.payload
    FROM scoped s JOIN commercial_projections p
      ON p.user_id = :owner AND p.conversation_id = s.id
    WHERE :use_projections AND p.built_generation = p.generation
      AND p.format BETWEEN :min_format AND :format
    UNION ALL
    SELECT s.id, s.contact_id, s.account_id, source.value
    FROM jsonb_each(:fallback) source JOIN scoped s ON s.id = CAST(source.key AS uuid)
),
matching_projects AS MATERIALIZED (
    SELECT f.id, jsonb_object_agg(p.data->>'id', to_jsonb(match.vehicles)) AS projects
    FROM fiches f
    CROSS JOIN LATERAL jsonb_array_elements(f.payload->'projects') p(data)
    CROSS JOIN LATERAL (
        SELECT ARRAY(
            SELECT v.data->>'id'
            FROM jsonb_array_elements(p.data->'vehicles') v(data)
            WHERE CAST(:model AS text) = CASE
                WHEN :catalog_ids ? (v.data->>'accepted_model_id') THEN v.data->>'accepted_model_id'
                ELSE :catalog_names ->> (v.data->>'model_key')
            END
        ) AS vehicles
    ) match
    WHERE (:model IS NOT NULL OR CAST(:stage AS text) IS NOT NULL)
      AND (:stage IS NULL OR COALESCE(p.data->>'sales_stage', 'unassigned') = :stage)
      AND (:model IS NULL OR cardinality(match.vehicles) > 0)
    GROUP BY f.id
),
work AS (
    SELECT f.id AS conversation_id, f.contact_id, f.account_id,
           a.id, a.type, a.status, a.title, a.created_at, a.due_at,
           a.project_id, a.vehicle_id, a.record_id, a.control, a.message_id,
           CAST(f.payload->>'revision' AS bigint) AS revision,
           CAST(f.payload->>'callback_allowed' AS boolean) AS callback_allowed,
           NULL::bigint AS opened_revision
    FROM fiches f
    LEFT JOIN matching_projects m ON m.id = f.id
    CROSS JOIN LATERAL jsonb_to_recordset(f.payload->'actions') AS a(
        id text, type text, status text, title text, created_at timestamptz, due_at timestamptz,
        project_id text, vehicle_id text, record_id text, control text, message_id uuid
    )
    WHERE (:model IS NULL AND :stage IS NULL) OR (
        m.id IS NOT NULL
        AND (a.project_id IS NULL OR m.projects ? a.project_id)
        AND (:model IS NULL OR a.vehicle_id IS NULL OR (m.projects -> a.project_id) ? a.vehicle_id)
    )
    UNION ALL
    SELECT s.id, s.contact_id, s.account_id,
           s.id::text || ':assistance:' || a.opened_revision, 'assistance', 'active', NULL,
           a.opened_at, NULL, NULL, NULL, a.opened_revision::text, 'assistance', NULL,
           a.revision, NULL, a.opened_revision
    FROM scoped s JOIN conversation_assistance a
      ON a.user_id = :owner AND a.conversation_id = s.id AND a.resolved_at IS NULL
    LEFT JOIN matching_projects m ON m.id = s.id
    WHERE (:model IS NULL AND :stage IS NULL) OR m.id IS NOT NULL
)
"""

QUEUE = text(WORK_CTES + """,
ranked AS MATERIALIZED (
    SELECT w.*, COALESCE(w.due_at, w.created_at) AS sort_time,
        CASE WHEN w.due_at < :as_of THEN 0
             WHEN w.due_at < :tomorrow THEN 1
             WHEN w.due_at IS NULL THEN 2 ELSE 3 END AS rank
    FROM work w
    WHERE CAST(:action_type AS text) IS NULL OR w.type = :action_type
),
page AS (
    SELECT * FROM ranked r
    WHERE CAST(:cursor_rank AS integer) IS NULL
        OR (r.rank, r.sort_time, r.id COLLATE "C") > (:cursor_rank, :cursor_time, :cursor_id)
    ORDER BY r.rank, r.sort_time, r.id COLLATE "C"
    LIMIT :page_size
),
details AS (
    SELECT p.*, project.data AS project,
        jsonb_build_object('id', c.id, 'profile_name', c.profile_name,
                           'phone_number', c.phone_number) AS customer,
        jsonb_build_object('id', w.id, 'display_name', w.display_name,
                           'phone_number', w.phone_number) AS account,
        assistance.triggers
    FROM page p
    JOIN contacts c ON c.user_id = :owner AND c.id = p.contact_id
    JOIN whatsapp_accounts w ON w.user_id = :owner AND w.id = p.account_id
    LEFT JOIN fiches f ON f.id = p.conversation_id AND p.project_id IS NOT NULL
    LEFT JOIN LATERAL (
        SELECT data FROM jsonb_array_elements(f.payload->'projects') selected(data)
        WHERE selected.data->>'id' = p.project_id
    ) project ON TRUE
    LEFT JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object('message_id', t.message_id, 'reason', t.reason)
                         ORDER BY t.revision, t.message_id, t.reason) AS triggers
        FROM conversation_assistance_triggers t
        WHERE p.opened_revision IS NOT NULL AND t.user_id = :owner
          AND t.conversation_id = p.conversation_id AND t.revision >= p.opened_revision
    ) assistance ON TRUE
)
SELECT count(*) AS total, count(DISTINCT contact_id) AS customers,
       count(DISTINCT conversation_id) AS conversations,
       count(*) FILTER (WHERE type = 'callback' AND callback_allowed IS DISTINCT FROM TRUE)
           AS blocked_callbacks,
       (SELECT jsonb_object_agg(rank, n)
          FROM (SELECT rank, count(*) AS n FROM ranked GROUP BY rank) priorities) AS by_rank,
       (SELECT jsonb_object_agg(type, n)
          FROM (SELECT type, count(*) AS n FROM ranked GROUP BY type) types) AS by_type,
       (SELECT jsonb_agg(to_jsonb(d) ORDER BY d.rank, d.sort_time, d.id COLLATE "C")
          FROM details d) AS items
FROM ranked
""").bindparams(
    bindparam("fallback", type_=JSONB),
    bindparam("catalog_ids", type_=JSONB),
    bindparam("catalog_names", type_=JSONB),
)
