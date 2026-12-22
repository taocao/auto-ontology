-- The ontology's data side: one business vocabulary over three source systems.
-- Written in the SQL that DuckDB and Postgres share, so both give the same views.
-- Every fact has: month, product and site (NULL when the fact has no such side).

CREATE VIEW onto.batch AS
SELECT x.batch, p.product, s.site, s.kind AS site_kind,
       CAST(date_trunc('month', q.disposition_date) AS date) AS month,
       b.mfg_date, q.disposition_date, q.disposition, q.reworked,
       CASE WHEN q.disposition = 'accepted' THEN 1 ELSE 0 END AS accepted,
       CASE WHEN q.reworked OR d.deviations IS NOT NULL OR q.disposition = 'rejected'
            THEN 0 ELSE 1 END AS right_first_time,
       q.disposition_date - b.mfg_date AS release_days,
       COALESCE(d.deviations, 0) AS deviations,
       b.std_conv_cost, b.act_conv_cost
FROM sap.batch b
JOIN mdm.batch_xref x ON x.charg = b.charg
JOIN mdm.product_xref p ON p.matnr = b.matnr
JOIN mdm.site_xref s ON s.werks = b.werks
JOIN veeva.batch_disposition q ON q.veeva_batch_no = x.veeva_batch_no
LEFT JOIN (SELECT veeva_batch_no, count(*) AS deviations
           FROM veeva.deviation GROUP BY veeva_batch_no) d
       ON d.veeva_batch_no = x.veeva_batch_no;

CREATE VIEW onto.batch_cost AS
SELECT x.batch, p.product, s.site,
       CAST(date_trunc('month', b.mfg_date) AS date) AS month,
       b.std_conv_cost, b.act_conv_cost
FROM sap.batch b
JOIN mdm.batch_xref x ON x.charg = b.charg
JOIN mdm.product_xref p ON p.matnr = b.matnr
JOIN mdm.site_xref s ON s.werks = b.werks;

CREATE VIEW onto.order_line AS
SELECT o.order_line, p.product, CAST(NULL AS varchar) AS site,
       CAST(date_trunc('month', o.requested_date) AS date) AS month,
       CASE WHEN o.delivered_date <= o.requested_date
             AND o.delivered_units >= o.ordered_units THEN 1 ELSE 0 END AS on_time_in_full,
       CASE WHEN o.delivered_units < o.ordered_units
            THEN o.order_value * (1 - o.delivered_units / o.ordered_units)
            ELSE 0 END AS backorder_value,
       o.order_value
FROM sap.order_line o
JOIN mdm.product_xref p ON p.matnr = o.matnr;

CREATE VIEW onto.demand AS
SELECT p.product, CAST(NULL AS varchar) AS site, d.month, d.actual_units,
       d.actual_units - abs(d.actual_units - d.forecast_units) AS accurate_units
FROM sap.demand d
JOIN mdm.product_xref p ON p.matnr = d.matnr
WHERE d.actual_units IS NOT NULL;

CREATE VIEW onto.stock AS
SELECT p.product, CAST(NULL AS varchar) AS site, s.month,
       s.stock_units, s.stock_value, s.writeoff_value,
       (SELECT avg(d.forecast_units) FROM sap.demand d
         WHERE d.matnr = s.matnr AND d.month > s.month
           AND d.month <= s.month + INTERVAL '3 months') AS next_demand_units
FROM sap.stock s
JOIN mdm.product_xref p ON p.matnr = s.matnr;

CREATE VIEW onto.deviation AS
SELECT v.deviation_id, x.batch, p.product, s.site,
       CAST(date_trunc('month', v.opened) AS date) AS month,
       CASE WHEN v.recurring THEN 1 ELSE 0 END AS recurring
FROM veeva.deviation v
JOIN mdm.batch_xref x ON x.veeva_batch_no = v.veeva_batch_no
JOIN sap.batch b ON b.charg = x.charg
JOIN mdm.product_xref p ON p.matnr = b.matnr
JOIN mdm.site_xref s ON s.werks = b.werks;

CREATE VIEW onto.lab_oos AS
SELECT o.oos_id, x.batch, p.product, s.site,
       CAST(date_trunc('month', o.test_date) AS date) AS month,
       CASE WHEN o.invalidated THEN 1 ELSE 0 END AS invalidated
FROM veeva.oos o
JOIN mdm.batch_xref x ON x.veeva_batch_no = o.veeva_batch_no
JOIN sap.batch b ON b.charg = x.charg
JOIN mdm.product_xref p ON p.matnr = b.matnr
JOIN mdm.site_xref s ON s.werks = b.werks;

-- One row per CAPA per month end at which it was open.
CREATE VIEW onto.open_capa AS
SELECT c.capa_id, CAST(NULL AS varchar) AS product, s.site, k.month,
       CASE WHEN c.due < k.month + INTERVAL '1 month' - INTERVAL '1 day'
            THEN 1 ELSE 0 END AS overdue
FROM veeva.capa c
JOIN mdm.site_xref s ON s.veeva_name = c.site_name
JOIN mdm.calendar k ON c.opened < k.month + INTERVAL '1 month'
 AND (c.closed IS NULL OR c.closed >= k.month + INTERVAL '1 month');

CREATE VIEW onto.complaint AS
SELECT p.product, CAST(NULL AS varchar) AS site, d.month,
       d.units AS distributed_units, COALESCE(c.complaints, 0) AS complaints
FROM (SELECT matnr, CAST(date_trunc('month', delivered_date) AS date) AS month,
             sum(delivered_units) AS units
      FROM sap.order_line GROUP BY 1, 2) d
JOIN mdm.product_xref p ON p.matnr = d.matnr
LEFT JOIN (SELECT product_name, CAST(date_trunc('month', received) AS date) AS month,
                  count(*) AS complaints
           FROM veeva.complaint GROUP BY 1, 2) c
       ON c.product_name = p.veeva_name AND c.month = d.month;

CREATE VIEW onto.external_delivery AS
SELECT x.batch, p.product, s.site,
       CAST(date_trunc('month', r.planned_delivery) AS date) AS month,
       CASE WHEN r.actual_delivery <= r.planned_delivery THEN 1 ELSE 0 END AS on_time,
       r.theoretical_units, r.delivered_units
FROM cmo.batch_report r
JOIN mdm.batch_xref x ON x.cmo_batch_ref = r.cmo_batch_ref
JOIN sap.batch b ON b.charg = x.charg
JOIN mdm.product_xref p ON p.matnr = b.matnr
JOIN mdm.site_xref s ON s.cmo_code = r.cmo_code;
