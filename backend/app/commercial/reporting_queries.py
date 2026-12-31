"""One set of reporting records for both aggregate counts and drilldowns."""

from sqlalchemy import TextClause, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

from app.commercial.queue_query import WORK_CTES

REPORT_CTES = WORK_CTES + """,
eligible_conversations AS MATERIALIZED (
    SELECT s.* FROM scoped s
    WHERE (:model IS NULL AND CAST(:stage AS text) IS NULL)
       OR EXISTS (SELECT 1 FROM matching_projects m WHERE m.id = s.id)
),
first_contact_threads AS (
    SELECT DISTINCT ON (contact_id) contact_id, id, created_at
    FROM eligible_conversations
    ORDER BY contact_id, created_at, id
),
new_people AS (
    SELECT c.id AS contact_id, t.id AS conversation_id,
           CASE WHEN CAST(:account AS uuid) IS NULL THEN c.created_at ELSE t.created_at END AS created_at
    FROM contacts c LEFT JOIN first_contact_threads t ON t.contact_id = c.id
    WHERE c.user_id = :owner
      AND ((:account IS NULL AND :model IS NULL AND :stage IS NULL) OR t.id IS NOT NULL)
      AND (CAST(:label AS uuid) IS NULL OR EXISTS (
          SELECT 1 FROM contact_labels l
          WHERE l.user_id = :owner AND l.contact_id = c.id AND l.label_id = :label
      ))
),
active_threads AS (
    SELECT s.id, s.contact_id, activity.message_timestamp
    FROM eligible_conversations s
    CROSS JOIN LATERAL (
        SELECT m.message_timestamp FROM messages m
        WHERE m.user_id = :owner AND m.conversation_id = s.id
          AND m.message_timestamp >= :start_at AND m.message_timestamp < :until
          AND (m.direction = 'inbound' OR m.status IN ('sent', 'delivered', 'read'))
        ORDER BY m.message_timestamp DESC LIMIT 1
    ) activity
),
assisted_contacts AS (
    SELECT DISTINCT ON (contact_id) contact_id, conversation_id, record_id, created_at
    FROM work WHERE type = 'assistance'
    ORDER BY contact_id, created_at DESC, conversation_id
),
projects AS MATERIALIZED (
    SELECT f.id, f.contact_id, p.data->>'id' AS project_id, p.data,
           COALESCE(p.data->>'sales_stage', 'unassigned') AS stage
    FROM fiches f CROSS JOIN LATERAL jsonb_array_elements(f.payload->'projects') p(data)
),
open_projects AS MATERIALIZED (
    SELECT p.* FROM projects p LEFT JOIN matching_projects m ON m.id = p.id
    WHERE CAST(p.data->>'active' AS boolean) AND p.stage NOT IN ('won', 'lost')
      AND ((:model IS NULL AND :stage IS NULL) OR m.projects ? p.project_id)
),
project_vehicle_models AS (
    SELECT p.id, p.contact_id, p.project_id, v.data->>'model' AS name, v.data->>'model_key' AS name_key,
           CASE WHEN :catalog_ids ? (v.data->>'accepted_model_id') THEN v.data->>'accepted_model_id'
                ELSE :catalog_names ->> (v.data->>'model_key') END AS model_id
    FROM open_projects p CROSS JOIN LATERAL jsonb_array_elements(p.data->'vehicles') v(data)
),
vehicle_interests AS (
    SELECT v.id, v.contact_id, v.project_id,
           COALESCE('model:' || v.model_id, 'unresolved:' || v.name_key, 'unknown') AS bucket,
           COALESCE(min(concat_ws(' ', catalog.make, catalog.model))
                    FILTER (WHERE catalog.id IS NOT NULL), min(v.name COLLATE "C")) AS label
    FROM project_vehicle_models v
    LEFT JOIN vehicle_models catalog ON catalog.user_id = :owner AND catalog.id = CAST(v.model_id AS uuid)
    WHERE :model IS NULL OR v.model_id = :model
    GROUP BY v.id, v.contact_id, v.project_id, bucket
),
period_outcomes AS (
    SELECT p.id, p.contact_id, p.project_id, latest.stage, latest.recorded_at
    FROM projects p
    CROSS JOIN LATERAL (
        SELECT item.data->>'stage' AS stage, CAST(item.data->>'recorded_at' AS timestamptz) AS recorded_at
        FROM jsonb_array_elements(p.data->'stage_history') WITH ORDINALITY item(data, position)
        WHERE CAST(item.data->>'recorded_at' AS timestamptz) < :until
        ORDER BY item.position DESC LIMIT 1
    ) latest
    WHERE latest.stage IN ('won', 'lost') AND latest.recorded_at >= :start_at
      AND (:stage IS NULL OR latest.stage = :stage)
      AND (:model IS NULL OR EXISTS (
          SELECT 1 FROM jsonb_array_elements(p.data->'vehicles') v(data)
          WHERE :model = CASE
              WHEN :catalog_ids ? (v.data->>'accepted_model_id') THEN v.data->>'accepted_model_id'
              ELSE :catalog_names ->> (v.data->>'model_key') END
      ))
),
entries(metric, bucket, id, conversation_id, contact_id, project_id, record_id,
        control, label, recorded_at, weight) AS (
    SELECT 'new_customers', NULL, contact_id::text, conversation_id, contact_id,
           NULL, NULL, NULL, NULL, created_at, 1
    FROM new_people WHERE created_at >= :start_at AND created_at < :until
    UNION ALL
    SELECT 'active_conversations', NULL, id::text, id, contact_id,
           NULL, NULL, NULL, NULL, message_timestamp, 1
    FROM active_threads
    UNION ALL
    SELECT metric.name, NULL, s.id::text, s.id, s.contact_id,
           NULL, NULL, NULL, NULL, NULL, metric.weight
    FROM eligible_conversations s
    CROSS JOIN LATERAL (VALUES ('unread_messages', s.unread_count), ('unread_conversations', 1))
        metric(name, weight)
    WHERE s.unread_count > 0
    UNION ALL
    SELECT 'assistance_customers', NULL, contact_id::text, conversation_id, contact_id,
           NULL, record_id, 'assistance', NULL, created_at, 1
    FROM assisted_contacts
    UNION ALL
    SELECT metric.name, CASE WHEN metric.name = 'documents' THEN w.status END,
           w.id, w.conversation_id, w.contact_id, w.project_id, w.record_id,
           w.control, w.title, w.created_at, 1
    FROM work w
    CROSS JOIN LATERAL (VALUES
        ('assistance_conversations', w.type = 'assistance'),
        ('pending_quotations', w.type = 'quotation_request'),
        ('documents', w.type IN ('document_receipt', 'document_verification')),
        ('callbacks', w.type = 'callback'),
        ('overdue_callbacks', w.type = 'callback' AND w.due_at < :as_of),
        ('blocked_callbacks', w.type = 'callback' AND w.callback_allowed IS DISTINCT FROM TRUE),
        ('follow_ups', w.type = 'follow_up'),
        ('upcoming_follow_ups', w.type = 'follow_up' AND w.status = 'scheduled' AND w.due_at >= :as_of),
        ('await_information', w.type = 'await_information')
    ) metric(name, eligible)
    WHERE metric.eligible
    UNION ALL
    SELECT metric.name, metric.bucket, p.id::text || ':' || p.project_id, p.id, p.contact_id,
           p.project_id, p.project_id, 'fiche_project', NULL, NULL, 1
    FROM open_projects p
    CROSS JOIN LATERAL (VALUES ('sales_stages', p.stage), ('payment_methods', p.data->>'payment'))
        metric(name, bucket)
    UNION ALL
    SELECT 'vehicle_interests', bucket, id::text || ':' || project_id, id, contact_id,
           project_id, project_id, 'fiche_project', label, NULL, 1
    FROM vehicle_interests
    UNION ALL
    SELECT 'outcomes', stage, id::text || ':' || project_id, id, contact_id,
           project_id, project_id, 'fiche_project', NULL, recorded_at, 1
    FROM period_outcomes
)
"""


def report_query(sql: str) -> TextClause:
    return text(REPORT_CTES + sql).bindparams(
        bindparam("fallback", type_=JSONB),
        bindparam("catalog_ids", type_=JSONB),
        bindparam("catalog_names", type_=JSONB),
    )


SUMMARY = report_query("""
SELECT metric, bucket, sum(weight) AS count, min(label COLLATE "C") AS label
FROM entries GROUP BY metric, bucket ORDER BY metric, bucket
""")

DRILLDOWN = report_query(""",
selected AS MATERIALIZED (
    SELECT * FROM entries WHERE metric = :metric AND bucket IS NOT DISTINCT FROM CAST(:bucket AS text)
),
page AS (
    SELECT * FROM selected
    WHERE CAST(:after AS text) IS NULL OR id COLLATE "C" > :after
    ORDER BY id COLLATE "C" LIMIT :limit
),
details AS (
    SELECT p.*, p.weight AS count,
           jsonb_build_object('id', c.id, 'profile_name', c.profile_name,
                              'phone_number', c.phone_number) AS customer,
           CASE WHEN w.id IS NOT NULL THEN
               jsonb_build_object('id', w.id, 'display_name', w.display_name,
                                  'phone_number', w.phone_number)
           END AS account
    FROM page p
    JOIN contacts c ON c.user_id = :owner AND c.id = p.contact_id
    LEFT JOIN conversations s ON s.user_id = :owner AND s.id = p.conversation_id
    LEFT JOIN whatsapp_accounts w ON w.user_id = :owner AND w.id = s.whatsapp_account_id
)
SELECT COALESCE((SELECT sum(weight) FROM selected), 0) AS total,
       (SELECT jsonb_agg(to_jsonb(details) ORDER BY id COLLATE "C") FROM details) AS items
""")
