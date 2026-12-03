from contextlib import closing
from datetime import date, datetime
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import json
import logging
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit
import uuid
import webbrowser

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'company.sqlite'
LOG = logging.getLogger('sql')
NET_SHIPMENT_QUANTITY = """MAX(0,sl.quantity-COALESCE(
    (SELECT SUM(r.quantity) FROM returns r WHERE r.shipment_line_id=sl.id),0))"""
ORDER_LINES = f"""
SELECT l.id,l.label,l.order_id,
       COALESCE((SELECT rl.quantity FROM revision_lines rl
                 JOIN approved_revisions r ON r.id=rl.revision_id
                 WHERE rl.line_id=l.id AND r.order_id=l.order_id
                 ORDER BY r.version DESC LIMIT 1),l.quantity) AS quantity,
       COALESCE((SELECT SUM({NET_SHIPMENT_QUANTITY}) FROM shipment_lines sl
                 JOIN shipments s ON s.id=sl.shipment_id
                 WHERE sl.line_id=l.id AND s.voided_at IS NULL),0) AS delivered
FROM order_lines l
WHERE l.order_id=? ORDER BY l.id
"""
JOB_LINES = f"""
SELECT l.id,l.label,l.order_id,jl.allocated AS quantity,o.status AS order_status,
       COALESCE((SELECT SUM({NET_SHIPMENT_QUANTITY}) FROM shipment_lines sl
                 JOIN shipments s ON s.id=sl.shipment_id
                 WHERE sl.line_id=l.id AND s.job_id=jl.job_id
                   AND s.voided_at IS NULL),0) AS delivered
FROM job_lines jl JOIN order_lines l ON l.id=jl.line_id
JOIN orders o ON o.id=l.order_id
WHERE jl.job_id=? ORDER BY l.id
"""
# Planned quantity per delivery site for each order line, with what was
# actually shipped to that site (voided shipments excluded).
SITE_PLANS = """
SELECT l.id AS line_id,l.label,s.label AS site,d.quantity AS planned,
       COALESCE((SELECT SUM(sl.quantity) FROM shipment_lines sl
                 JOIN shipments sh ON sh.id=sl.shipment_id
                 WHERE sl.line_id=l.id AND sh.site_id=d.site_id
                   AND sh.voided_at IS NULL),0) AS delivered
FROM destination_splits d
JOIN order_lines l ON l.id=d.line_id
LEFT JOIN sites s ON s.id=d.site_id
WHERE l.id IN ({lines}) ORDER BY l.id,d.site_id,d.id
"""
RETURN_RECORDS = """
SELECT r.id,j.number AS job_number,s.shipped_on,t.label AS site,s.tracking,
       l.label,r.quantity,r.reason
FROM returns r
JOIN shipment_lines sl ON sl.id=r.shipment_line_id
JOIN shipments s ON s.id=sl.shipment_id
JOIN jobs j ON j.id=s.job_id
JOIN order_lines l ON l.id=sl.line_id
LEFT JOIN sites t ON t.id=s.site_id
"""

class Handler(SimpleHTTPRequestHandler):
    def query(self, db, sql, params=()):
        if self.server.sql_logging:
            LOG.info('%s %s %s %s', self.command, self.path, ' '.join(sql.split()),
                     json.dumps(params, ensure_ascii=False))
        return db.execute(sql, params)

    def rows(self, db, sql, params=()):
        return [dict(row) for row in self.query(db, sql, params)]

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith('/api/'):
            self.run_api()
        else:
            super().do_GET()

    def do_POST(self):
        self.run_api()

    def run_api(self):
        try:
            with closing(sqlite3.connect(DB.as_uri() + '?mode=rw', uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys = ON')
                with db:
                    result = self.read(db) if self.command == 'GET' else self.write(db)
            self.send_json(result)
        except LookupError as error:
            self.send_json({'error': str(error)}, HTTPStatus.NOT_FOUND)
        except (ValueError, TypeError, sqlite3.IntegrityError) as error:
            self.send_json({'error': str(error)}, HTTPStatus.BAD_REQUEST)
        except sqlite3.Error:
            LOG.exception('Database operation failed')
            self.send_json({'error': 'DB処理に失敗しました'}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def read(self, db):
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/outsourcing', self.path):
            return self.rows(db, """SELECT o.id,v.name AS vendor,v.service,o.reference,
                                           o.ordered_on,o.promised_on,o.state
                                    FROM outsourcing o LEFT JOIN vendors v ON v.id=o.vendor_id
                                    WHERE o.job_id=?
                                    ORDER BY o.promised_on IS NULL,o.promised_on,o.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/shipments', self.path):
            return self.rows(db, """SELECT s.id,s.shipped_on,s.tracking,s.voided_at,t.label AS site
                                    FROM shipments s LEFT JOIN sites t ON t.id=s.site_id
                                    WHERE s.job_id=? ORDER BY s.shipped_on,s.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/returns', self.path):
            return self.rows(db, RETURN_RECORDS + """
                               WHERE s.job_id=? ORDER BY s.shipped_on,s.id,sl.id,r.id
                           """, (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/receipts', self.path):
            return self.shipment_receipts(db, int(match[1]))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/step-machines', self.path):
            return self.rows(db, """SELECT s.sequence,t.name AS process,m.name AS machine
                                    FROM process_steps s
                                    LEFT JOIN process_types t ON t.id=s.process_id
                                    LEFT JOIN machines m ON m.id=s.machine_id
                                    WHERE s.job_id=?
                                    ORDER BY s.sequence IS NULL,s.sequence,s.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/quality-findings', self.path):
            return self.quality_findings(db, int(match[1]))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/failed-check-findings', self.path):
            return self.rows(db, """SELECT c.id AS check_id,p.name AS process,r.started_on,r.ended_on,
                                           c.inspected,c.rejected,f.finding
                                    FROM quality_checks c JOIN step_runs r ON r.id=c.run_id
                                    JOIN process_steps s ON s.id=r.step_id
                                    LEFT JOIN process_types p ON p.id=s.process_id
                                    LEFT JOIN quality_findings f ON f.check_id=c.id
                                    WHERE s.job_id=? AND c.outcome='failed'
                                    ORDER BY s.sequence,r.id,c.id,f.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/quality-checks', self.path):
            return self.rows(db, """SELECT r.id,r.started_on,r.ended_on,t.name AS process
                                    FROM step_runs r JOIN process_steps s ON s.id=r.step_id
                                    LEFT JOIN process_types t ON t.id=s.process_id
                                    WHERE s.job_id=? ORDER BY s.sequence,r.id""", (int(match[1]),))
        url = urlsplit(self.path)
        if url.path == '/api/production/staff-on-duty':
            day = parse_qs(url.query).get('on', [''])[-1]
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                    raise ValueError
                date.fromisoformat(day)  # rejects impossible dates such as 2026-02-30
            except ValueError:
                raise ValueError('日付を指定してください') from None
            # Production staff who have a shift on the given day.
            return self.rows(db, """SELECT s.id,s.name,sh.work_on,sh.starts_at,sh.ends_at
                                    FROM staff_shifts sh JOIN staff s ON s.id=sh.staff_id
                                    WHERE sh.work_on=? AND s.department='production'
                                    ORDER BY sh.starts_at IS NULL,sh.starts_at,s.id,sh.id""", (day,))
        if url.path == '/api/production/machine-steps':
            return self.machine_steps(db, parse_qs(url.query))
        if self.path == '/api/master':
            return {
                'customers': self.rows(db, 'SELECT id,name FROM customers ORDER BY name'),
                'products': self.rows(db, 'SELECT id,name FROM products WHERE active=1 ORDER BY id'),
                'staff': self.rows(db, "SELECT id,name FROM staff WHERE department='production' AND active=1 ORDER BY id"),
                'sites': self.rows(db, 'SELECT id,customer_id,label FROM sites ORDER BY id'),
                'machines': self.rows(db, 'SELECT id,name,location FROM machines ORDER BY id'),
            }
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/returnable-lines', self.path):
            return self.rows(db, """
                SELECT sl.id,l.label,s.tracking,s.shipped_on,t.label AS site,
                       sl.quantity-COALESCE((SELECT SUM(r.quantity) FROM returns r
                                             WHERE r.shipment_line_id=sl.id),0) AS remaining
                FROM shipment_lines sl JOIN shipments s ON s.id=sl.shipment_id
                JOIN order_lines l ON l.id=sl.line_id
                LEFT JOIN sites t ON t.id=s.site_id
                WHERE s.job_id=? AND s.voided_at IS NULL
                ORDER BY s.shipped_on,s.id,sl.id
            """, (int(match[1]),))
        if self.path == '/api/production/inventory-lots':
            return self.rows(db, """SELECT l.id,m.name,l.lot_code,l.remaining
                                    FROM inventory_lots l JOIN materials m ON m.id=l.material_id
                                    ORDER BY m.name,l.lot_code,l.id""")
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/due-changes', self.path):
            return self.due_changes(db, int(match[1]))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/sites', self.path):
            return self.rows(db, """SELECT jl.line_id,s.id,s.label
                                    FROM job_lines jl
                                    JOIN order_lines l ON l.id=jl.line_id
                                    JOIN orders o ON o.id=l.order_id
                                    JOIN sites s ON s.customer_id=o.customer_id
                                    WHERE jl.job_id=? ORDER BY s.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/customers/(\d+)', self.path):
            customer = self.query(db, 'SELECT id,name,code FROM customers WHERE id=?',
                                  (int(match[1]),)).fetchone()
            if not customer:
                raise LookupError('取引先が見つかりません')
            contacts = self.rows(db, """SELECT name,email,role FROM customer_contacts
                                        WHERE customer_id=? ORDER BY id""", (customer['id'],))
            return dict(customer) | {'contacts': contacts}
        if url.path == '/api/sales/urgent-notes':
            keyword = parse_qs(url.query).get('q', [''])[-1].strip()
            if not keyword:
                raise ValueError('検索する語句を入力してください')
            # Only notes of orders tagged 至急 whose body contains the keyword.
            return self.rows(db, """SELECT o.id AS order_id,o.number,o.title,c.name AS customer,
                                           n.recorded_on,s.name AS author,n.body
                                    FROM order_notes n
                                    JOIN orders o ON o.id=n.order_id
                                    LEFT JOIN customers c ON c.id=o.customer_id
                                    LEFT JOIN staff s ON s.id=n.staff_id
                                    WHERE instr(n.body, ?) > 0
                                      AND EXISTS (SELECT 1 FROM order_tags t WHERE t.order_id=o.id
                                                    AND TRIM(t.label,char(9,10,11,12,13,32,12288))='至急')
                                    ORDER BY n.recorded_on IS NULL,n.recorded_on,n.id""", (keyword,))
        if match := re.fullmatch(r'/api/sales/customers/(\d+)/contacts', self.path):
            return self.rows(db, """SELECT id,name,email,role FROM customer_contacts
                                    WHERE customer_id=? ORDER BY id""", (int(match[1]),))
        if self.path == '/api/sales/draft-quotes':
            return self.draft_quotes(db)
        if self.path == '/api/sales/accepted-quotes':
            return self.accepted_quotes(db)
        if self.path == '/api/sales/orders':
            # expected_amount = sum of (confirmed quantity x unit price) over the
            # order's lines, using the same quantity as the order detail. It is
            # NULL when the order has no lines or a line has no unit price.
            return self.rows(db, """SELECT o.*,c.name AS customer,
                                           (SELECT CASE WHEN COUNT(*)=0 OR COUNT(*)<>COUNT(a.amount)
                                                        THEN NULL ELSE SUM(a.amount) END
                                            FROM (SELECT l.unit_price*COALESCE(
                                                      (SELECT rl.quantity FROM revision_lines rl
                                                       JOIN approved_revisions r ON r.id=rl.revision_id
                                                       WHERE rl.line_id=l.id AND r.order_id=l.order_id
                                                       ORDER BY r.version DESC LIMIT 1),l.quantity) AS amount
                                                  FROM order_lines l WHERE l.order_id=o.id) a) AS expected_amount
                                    FROM orders o
                                    JOIN customers c ON c.id=o.customer_id ORDER BY o.number""")
        if url.path == '/api/production/jobs':
            filters = parse_qs(url.query)
            if (set(filters) - {'outsourcing', 'owner', 'cancelled', 'inspection'}
                    or filters.get('outsourcing', ['overdue']) != ['overdue']
                    or filters.get('owner', ['none']) != ['none']
                    or filters.get('cancelled', ['include']) != ['include']
                    or filters.get('inspection', ['waiting']) != ['waiting']):
                raise ValueError('絞り込み条件が不正です')
            overdue_only = 'outsourcing' in filters
            unassigned_only = 'owner' in filters
            include_cancelled = 'cancelled' in filters
            awaiting_inspection = 'inspection' in filters
            # "Unassigned" = no owner set, or the owner no longer exists in staff.
            return self.rows(db, """SELECT j.*,s.name AS owner,
                                           EXISTS (SELECT 1 FROM job_due_changes c
                                                   WHERE c.job_id=j.id AND c.acknowledged_at IS NULL
                                                     AND c.superseded_at IS NULL) AS due_change_pending
                                    FROM jobs j
                                    LEFT JOIN staff s ON s.id=j.owner_id
                                    WHERE (? OR j.status IS NOT 'queued' OR NOT (
                                        EXISTS (SELECT 1 FROM job_lines WHERE job_id=j.id)
                                        AND NOT EXISTS (
                                            SELECT 1 FROM job_lines jl
                                            JOIN order_lines l ON l.id=jl.line_id
                                            JOIN orders o ON o.id=l.order_id
                                            WHERE jl.job_id=j.id AND o.status IS NOT 'cancelled'
                                        )
                                    ))
                                    AND (NOT ? OR EXISTS (
                                        SELECT 1 FROM outsourcing o
                                        WHERE o.job_id=j.id AND o.state='sent'
                                          AND date(o.promised_on) < date('now','+9 hours')
                                    ))
                                      AND (NOT ? OR s.id IS NULL)
                                    AND (NOT ? OR EXISTS (
                                        -- The current step is the first unfinished one in work order.
                                        SELECT 1 FROM process_steps ps
                                        JOIN process_types t ON t.id=ps.process_id
                                        WHERE t.code='CHECK' AND ps.id=(
                                            SELECT id FROM process_steps
                                            WHERE job_id=j.id AND state IS NOT 'done'
                                            ORDER BY sequence IS NULL,sequence,id LIMIT 1)
                                    ))
                                    ORDER BY j.id""", (include_cancelled, overdue_only, unassigned_only, awaiting_inspection))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/destination-splits', self.path):
            return self.rows(db, """SELECT l.id AS line_id,s.id,s.label,d.quantity
                                    FROM order_lines l
                                    JOIN orders o ON o.id=l.order_id
                                    JOIN sites s ON s.customer_id=o.customer_id
                                    LEFT JOIN destination_splits d ON d.line_id=l.id AND d.site_id=s.id
                                    WHERE o.id=? ORDER BY l.id,s.id,d.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/tags', self.path):
            return self.rows(db, 'SELECT label FROM order_tags WHERE order_id=? ORDER BY id', (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)', self.path):
            return self.rows(db, ORDER_LINES, (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/site-plans', self.path):
            return self.rows(db, SITE_PLANS.format(lines='SELECT id FROM order_lines WHERE order_id=?'),
                             (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/site-plans', self.path):
            return self.rows(db, SITE_PLANS.format(lines='SELECT line_id FROM job_lines WHERE job_id=?'),
                             (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/holds', self.path):
            return self.order_holds(db, int(match[1]))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/line-jobs', self.path):
            return self.rows(db, """SELECT jl.line_id,j.id AS job_id,j.number
                                    FROM job_lines jl
                                    JOIN order_lines l ON l.id=jl.line_id
                                    JOIN jobs j ON j.id=jl.job_id
                                    WHERE l.order_id=? ORDER BY jl.line_id,j.number""", (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/returns', self.path):
            return self.rows(db, RETURN_RECORDS + """
                               WHERE l.order_id=? ORDER BY s.shipped_on,s.id,sl.id,r.id
                           """, (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/note-entry', self.path):
            return self.note_entry(db, int(match[1]))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/tasks', self.path):
            return self.rows(db, """SELECT t.id,t.title,t.due_on,s.name AS staff
                                    FROM sales_tasks t LEFT JOIN staff s ON s.id=t.staff_id
                                    WHERE t.order_id=? AND (t.closed_on IS NULL OR t.closed_on='')
                                    ORDER BY t.due_on IS NULL,t.due_on,t.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/artwork-reviews', self.path):
            return self.artwork_reviews(db, int(match[1]))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/invoices', self.path):
            return self.rows(db, """
                WITH totals AS (
                    SELECT i.number, i.issued_on,
                           COALESCE((SELECT SUM(l.amount) FROM invoice_lines l WHERE l.invoice_id=i.id),0) AS billed,
                           COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.invoice_id=i.id),0) AS paid
                    FROM invoices i WHERE i.order_id=?
                )
                SELECT *, billed-paid AS outstanding
                FROM totals ORDER BY issued_on, number
            """, (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/payments', self.path):
            return self.order_payments(db, int(match[1]))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/invoice-lines', self.path):
            return self.rows(db, """SELECT i.number,l.label,il.quantity,il.amount
                                    FROM invoice_lines il
                                    JOIN invoices i ON i.id=il.invoice_id
                                    LEFT JOIN order_lines l ON l.id=il.line_id
                                    WHERE i.order_id=?
                                    ORDER BY i.issued_on,i.number,il.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/sales/customers/(\d+)/terms', self.path):
            customer = self.query(db, 'SELECT name,code FROM customers WHERE id=?',
                                  (int(match[1]),)).fetchone()
            if not customer:
                raise LookupError('取引先が見つかりません')
            terms = self.rows(db, """SELECT billing_closing_day,payment_days,tax_mode FROM customer_terms
                                     WHERE customer_id=? ORDER BY id""", (int(match[1]),))
            return dict(customer) | {'terms': terms}
        if match := re.fullmatch(r'/api/(sales/orders|production/jobs)/(\d+)/revision-quantities', self.path):
            lines = ('SELECT id FROM order_lines WHERE order_id=?' if match[1] == 'sales/orders'
                     else 'SELECT line_id FROM job_lines WHERE job_id=?')
            def revision(column, condition):
                return f"""(SELECT {column} FROM revision_lines rl JOIN revisions r ON r.id=rl.revision_id
                            WHERE rl.line_id=l.id AND r.order_id=l.order_id AND {condition}
                            ORDER BY r.version DESC,r.id DESC LIMIT 1)"""
            return self.rows(db, f"""SELECT l.id,l.label,
                                            {revision('rl.quantity', 'r.version=1')} AS initial_quantity,
                                            {revision('rl.quantity', 'r.approved_at IS NOT NULL')} AS approved_quantity,
                                            {revision('r.version', 'r.approved_at IS NOT NULL')} AS approved_version,
                                            {revision('rl.quantity', 'r.approved_at IS NULL')} AS unapproved_quantity,
                                            {revision('r.version', 'r.approved_at IS NULL')} AS unapproved_version
                                     FROM order_lines l WHERE l.id IN ({lines})
                                     ORDER BY l.id""", (int(match[2]),))
        if match := re.fullmatch(r'/api/(sales/orders|production/jobs)/(\d+)/artwork-versions', self.path):
            lines = ('SELECT id FROM order_lines WHERE order_id=?' if match[1] == 'sales/orders'
                     else 'SELECT line_id FROM job_lines WHERE job_id=?')
            return self.rows(db, f"""SELECT l.label,f.version_label,f.filename,f.submitted_at
                                     FROM artwork_files f JOIN order_lines l ON l.id=f.line_id
                                     WHERE f.line_id IN ({lines})
                                     ORDER BY f.line_id,f.submitted_at DESC,f.id DESC""", (int(match[2]),))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/status-history', self.path):
            return self.order_status_history(db, int(match[1]))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/cancelled-order-deliveries', self.path):
            return self.rows(db, """SELECT l.label,s.shipped_on,s.tracking,sl.quantity,s.voided_at
                                    FROM shipments s
                                    JOIN shipment_lines sl ON sl.shipment_id=s.id
                                    JOIN order_lines l ON l.id=sl.line_id
                                    JOIN orders o ON o.id=l.order_id
                                    WHERE s.job_id=? AND o.status='cancelled'
                                    ORDER BY s.shipped_on,s.id,sl.id""", (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)', self.path):
            return self.rows(db, JOB_LINES, (int(match[1]),))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/owner-history', self.path):
            return self.job_owner_history(db, int(match[1]))
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/step-runs', self.path):
            return self.step_runs(db, int(match[1]))
        raise LookupError('APIが見つかりません')

    def job_owner_history(self, db, job):
        return self.rows(db, """
            SELECT c.changed_at,former.name AS previous_owner,current.name AS next_owner
            FROM job_owner_changes c LEFT JOIN staff former ON former.id=c.old_owner_id
            LEFT JOIN staff current ON current.id=c.new_owner_id
            WHERE c.job_id=? ORDER BY c.changed_at,c.id
        """, (job,))

    def machine_steps(self, db, params):
        machine = params.get('machine', [''])[-1]
        day = params.get('on', [''])[-1]
        if not (machine.isascii() and machine.isdigit()):
            raise ValueError('設備を指定してください')
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                raise ValueError
            date.fromisoformat(day)  # rejects impossible dates such as 2026-02-30
        except ValueError:
            raise ValueError('日付を指定してください') from None
        if not self.query(db, 'SELECT 1 FROM machines WHERE id=?', (int(machine),)).fetchone():
            raise LookupError('設備が見つかりません')
        # process_steps has no scheduled date of its own, so the day is matched
        # against the due date of the job the step belongs to.
        return self.rows(db, """SELECT j.id AS job_id,j.number,j.title,j.due_on,
                                       s.sequence,t.name AS process,s.state
                                FROM process_steps s
                                JOIN jobs j ON j.id=s.job_id
                                LEFT JOIN process_types t ON t.id=s.process_id
                                WHERE s.machine_id=? AND j.due_on=?
                                ORDER BY j.number,s.sequence IS NULL,s.sequence,s.id""",
                         (int(machine), day))

    def write(self, db):
        size = int(self.headers.get('Content-Length', '0'))
        if size < 0 or size > 65536:
            raise ValueError('リクエストサイズが範囲外です')
        data = json.loads(self.rfile.read(size) or b'{}')
        if not isinstance(data, dict):
            raise ValueError('入力形式が不正です')
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/payments', self.path):
            return self.add_payment(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/destination-splits', self.path):
            return self.save_destination_split(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/customers/(\d+)/contacts', self.path):
            return self.add_customer_contact(db, int(match[1]), data)
        if self.path == '/api/sales/orders':
            return self.create_order(db, data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)', self.path):
            return self.update_payment_days(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/notes', self.path):
            return self.add_order_note(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/returns', self.path):
            return self.create_return(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/artwork-files', self.path):
            return self.add_artwork_file(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/confirm', self.path):
            return self.confirm_order(db, int(match[1]))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/due-change', self.path):
            return self.request_due_change(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/due-changes/acknowledge', self.path):
            return self.acknowledge_due_change(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/material-allocations', self.path):
            return self.reserve_material(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/assign', self.path):
            return self.assign(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/tasks/complete', self.path):
            return self.complete_sales_task(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/quality-checks', self.path):
            return self.record_quality_check(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/holds/release', self.path):
            return self.release_order_hold(db, int(match[1]), data)
        if self.path == '/api/production/deliveries':
            return self.deliver(db, data)
        if self.path == '/api/production/shifts':
            return self.create_shift(db, data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/receipts', self.path):
            return self.save_shipment_receipt(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/shipments/(\d+)/void', self.path):
            return self.void_shipment(db, int(match[1]))
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/artwork-reviews', self.path):
            return self.add_artwork_review(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/quotes/(\d+)/extend', self.path):
            return self.extend_quote(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/quality-findings/resolution', self.path):
            return self.append_quality_resolution(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/production/jobs/(\d+)/step-runs', self.path):
            return self.add_step_run(db, int(match[1]), data)
        if match := re.fullmatch(r'/api/sales/orders/(\d+)/tags', self.path):
            return self.add_order_tag(db, int(match[1]), data)
        raise LookupError('APIが見つかりません')

    @staticmethod
    def parse_payment_days(value):
        if isinstance(value, bool) or not (
            isinstance(value, int) or
            isinstance(value, str) and re.fullmatch(r'[0-9]+', value)
        ):
            raise ValueError('支払いまでの日数は0以上の整数を入力してください')
        days = int(value)
        if days > 9223372036854775807:
            raise ValueError('支払いまでの日数が範囲外です')
        return days

    def add_artwork_file(self, db, order, data):
        line = int(data.get('line', 0))
        filename = data.get('filename')
        if not isinstance(filename, str) or not filename.strip():
            raise ValueError('ファイル名を入力してください')
        filename = filename.strip()
        version_label = data.get('version_label')
        if not isinstance(version_label, str) or not version_label.strip():
            raise ValueError('版を入力してください')
        version_label = version_label.strip()
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM order_lines WHERE order_id=? AND id=?', (order, line)).fetchone():
            raise LookupError('この受注の明細が見つかりません')
        if self.query(db, 'SELECT 1 FROM artwork_files WHERE line_id=? AND version_label=?',
                      (line, version_label)).fetchone():
            raise ValueError('この明細には同じ版が登録されています')
        file_id = self.query(db, """INSERT INTO artwork_files(line_id,filename,version_label,submitted_at)
                                     VALUES(?,?,?,CURRENT_TIMESTAMP)""", (line,filename,version_label)).lastrowid
        return {'id': file_id}

    def extend_quote(self, db, quote_id, data):
        expires_on = data.get('expires_on')
        if not isinstance(expires_on, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', expires_on):
            raise ValueError('新しい有効期限を日付で指定してください')
        try:
            date.fromisoformat(expires_on)
        except ValueError:
            raise ValueError('新しい有効期限を日付で指定してください') from None
        quote = self.query(db, 'SELECT id,number,expires_on,status FROM quotes WHERE id=?',
                           (quote_id,)).fetchone()
        if not quote:
            raise LookupError('見積が見つかりません')
        if quote['status'] != 'draft':
            raise ValueError('有効期限を延長できるのは下書きの見積だけです')
        if quote['expires_on'] and expires_on <= quote['expires_on']:
            raise ValueError('新しい有効期限は現在の有効期限より後の日付を指定してください')
        # Only the expiry changes; the quote number and lines stay as they are.
        self.query(db, 'UPDATE quotes SET expires_on=? WHERE id=?', (expires_on, quote_id))
        return {'id': quote_id, 'number': quote['number'], 'expires_on': expires_on}

    def complete_sales_task(self, db, order, data):
        task = int(data.get('task', 0))
        closed_on = data.get('closed_on')
        if not isinstance(closed_on, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', closed_on):
            raise ValueError('完了日を入力してください')
        try:
            date.fromisoformat(closed_on)
        except ValueError:
            raise ValueError('完了日を入力してください') from None
        updated = self.query(db, """
            UPDATE sales_tasks SET closed_on=?
            WHERE id=? AND order_id=? AND (closed_on IS NULL OR closed_on='')
        """, (closed_on,task,order))
        if not updated.rowcount:
            if not self.query(db, 'SELECT 1 FROM sales_tasks WHERE id=? AND order_id=?', (task,order)).fetchone():
                raise LookupError('この受注の確認タスクが見つかりません')
            raise ValueError('この確認タスクはすでに完了しています')
        return {'id': task, 'closed_on': closed_on}

    def create_return(self, db, job, data):
        shipment_line = int(data.get('shipment_line', 0))
        quantity = data.get('quantity')
        if type(quantity) is not int and not (
                isinstance(quantity, str) and re.fullmatch(r'[0-9]+', quantity)):
            raise ValueError('返品数は1以上の整数を指定してください')
        quantity = int(quantity)
        if not 1 <= quantity <= 2**63-1:
            raise ValueError('返品数は1以上の有効な整数を指定してください')
        reason = data.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('返品理由を入力してください')
        db.execute('BEGIN IMMEDIATE')
        detail = self.query(db, """
            SELECT s.voided_at,sl.quantity,
                   COALESCE((SELECT SUM(r.quantity) FROM returns r WHERE r.shipment_line_id=sl.id),0) AS returned
            FROM shipment_lines sl JOIN shipments s ON s.id=sl.shipment_id
            WHERE sl.id=? AND s.job_id=?
        """, (shipment_line, job)).fetchone()
        if not detail:
            raise LookupError('この作業の出荷明細が見つかりません')
        if detail['voided_at'] is not None:
            raise ValueError('取消済みの出荷には返品を登録できません')
        if detail['returned'] + quantity > detail['quantity']:
            raise ValueError('返品数が出荷実績から既返品数を引いた残数を超えています')
        returned = self.query(db, 'INSERT INTO returns(shipment_line_id,quantity,reason) VALUES(?,?,?)',
                              (shipment_line, quantity, reason.strip())).lastrowid
        return {'id': returned}

    def add_customer_contact(self, db, customer, data):
        name = data.get('name')
        if not isinstance(name, str) or not name.strip():
            raise ValueError('連絡先名を入力してください')
        name = name.strip()
        email = data.get('email')
        if not isinstance(email, str) or not email.strip():
            raise ValueError('メールアドレスを入力してください')
        email = email.strip()
        role = data.get('role')
        if not isinstance(role, str) or not role.strip():
            raise ValueError('役割を入力してください')
        role = role.strip()
        if not re.fullmatch(r'[^\s@]+@[^\s@]+', email):
            raise ValueError('メールアドレスを正しく入力してください')
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM customers WHERE id=?', (customer,)).fetchone():
            raise LookupError('取引先が見つかりません')
        contact = self.query(db, """INSERT INTO customer_contacts(customer_id,name,email,role)
                                     VALUES(?,?,?,?)""", (customer,name,email,role)).lastrowid
        return {'id': contact}

    def draft_quotes(self, db):
        rows = self.rows(db, """SELECT q.id,q.number,q.title,q.expires_on,c.name AS customer,
                                        l.id AS line_id,p.name AS product,l.quantity,l.unit_price,
                                        l.quantity*l.unit_price AS amount
                                 FROM quotes q
                                 LEFT JOIN customers c ON c.id=q.customer_id
                                 LEFT JOIN quote_lines l ON l.quote_id=q.id
                                 LEFT JOIN products p ON p.id=l.product_id
                                 WHERE q.status='draft'
                                 ORDER BY q.number,q.id,l.id""")
        quotes = {}
        for row in rows:
            if row['id'] not in quotes:
                quotes[row['id']] = {
                    key: row[key] for key in ('id', 'number', 'title', 'expires_on', 'customer')
                } | {'lines': []}
            if row['line_id'] is not None:
                quotes[row['id']]['lines'].append({
                    key: row[key] for key in ('product', 'quantity', 'unit_price', 'amount')
                })
        for quote in quotes.values():
            amounts = [line['amount'] for line in quote['lines']]
            quote['total'] = None if None in amounts else sum(amounts)
        return list(quotes.values())

    def accepted_quotes(self, db):
        return self.rows(db, """SELECT q.number AS quote_number,q.title AS quote_title,
                                       c.name AS customer,o.*
                                FROM quotes q
                                JOIN quote_conversions qc ON qc.quote_id=q.id
                                JOIN orders o ON o.id=qc.order_id
                                JOIN customers c ON c.id=o.customer_id
                                WHERE q.status='accepted'
                                ORDER BY q.number,q.id""")

    def artwork_reviews(self, db, order):
        files = self.rows(db, """
            SELECT f.id,f.filename,f.version_label,l.label,
                   ROW_NUMBER() OVER (PARTITION BY f.line_id ORDER BY f.submitted_at DESC,f.id DESC)=1 AS latest
            FROM artwork_files f JOIN order_lines l ON l.id=f.line_id
            WHERE l.order_id=? ORDER BY f.line_id,f.submitted_at DESC,f.id DESC
        """, (order,))
        reviews = self.rows(db, """
            SELECT r.file_id,r.decision,r.note,r.checked_on,s.name AS reviewer
            FROM artwork_reviews r JOIN artwork_files f ON f.id=r.file_id
            JOIN order_lines l ON l.id=f.line_id LEFT JOIN staff s ON s.id=r.staff_id
            WHERE l.order_id=? ORDER BY r.checked_on,r.id
        """, (order,))
        staff = self.rows(db, "SELECT id,name FROM staff WHERE active=1 AND department='production' ORDER BY id")
        return {'files': files, 'reviews': reviews, 'staff': staff}

    def add_artwork_review(self, db, order, data):
        file_id = int(data.get('file', 0))
        staff = int(data.get('staff', 0))
        decision = data.get('decision')
        note = data.get('note', '')
        if decision not in ('approved', 'returned') or not isinstance(note, str):
            raise ValueError('審査結果と備考を確認してください')
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, "SELECT 1 FROM staff WHERE id=? AND department='production' AND active=1",
                          (staff,)).fetchone():
            raise ValueError('在籍中の担当者を選択してください')
        latest = self.query(db, """
            SELECT n.id FROM artwork_files f JOIN order_lines l ON l.id=f.line_id
            JOIN artwork_files n ON n.line_id=f.line_id
            WHERE f.id=? AND l.order_id=? ORDER BY n.submitted_at DESC,n.id DESC LIMIT 1
        """, (file_id, order)).fetchone()
        if not latest:
            raise LookupError('この受注の入稿ファイルが見つかりません')
        if latest['id'] != file_id:
            raise ValueError('最新版の入稿ファイルを選択してください')
        review = self.query(db, """INSERT INTO artwork_reviews(file_id,staff_id,decision,note,checked_on)
                                    VALUES(?,?,?,?,CURRENT_TIMESTAMP)""", (file_id,staff,decision,note.strip())).lastrowid
        return {'id': review}

    def save_destination_split(self, db, order, data):
        line = int(data.get('line', 0))
        site = int(data.get('site', 0))
        quantity = data.get('quantity')
        if type(quantity) is not int and not (
                isinstance(quantity, str) and re.fullmatch(r'[0-9]+', quantity)):
            raise ValueError('予定数は0以上の整数を指定してください')
        quantity = int(quantity)
        if not 0 <= quantity <= 2**63-1:
            raise ValueError('予定数は0以上の有効な整数を指定してください')
        db.execute('BEGIN IMMEDIATE')
        details = self.query(db, """
            SELECT o.status, o.customer_id,
                   COALESCE((SELECT rl.quantity FROM revision_lines rl
                             JOIN approved_revisions r ON r.id=rl.revision_id
                             WHERE rl.line_id=l.id AND r.order_id=o.id
                             ORDER BY r.version DESC LIMIT 1),l.quantity) AS confirmed
            FROM orders o JOIN order_lines l ON l.order_id=o.id
            WHERE o.id=? AND l.id=?
        """, (order, line)).fetchone()
        if not details:
            raise LookupError('受注明細が見つかりません')
        if details['status'] != 'confirmed':
            raise ValueError('納品予定数を変更できるのは確定済みの受注だけです')
        if not self.query(db, 'SELECT 1 FROM sites WHERE id=? AND customer_id=?',
                          (site, details['customer_id'])).fetchone():
            raise ValueError('受注の取引先に属する納品先を選択してください')
        splits = self.rows(db, 'SELECT id,site_id,quantity FROM destination_splits WHERE line_id=?', (line,))
        selected = [split for split in splits if split['site_id'] == site]
        if len(selected) > 1:
            raise ValueError('この納品先には複数の予定が登録されています')
        other_total = sum(split['quantity'] or 0 for split in splits if split['site_id'] != site)
        if other_total + quantity > details['confirmed']:
            raise ValueError('納品先ごとの予定数の合計が受注確定数を超えています')
        if selected:
            split = selected[0]['id']
            self.query(db, 'UPDATE destination_splits SET quantity=? WHERE id=?', (quantity, split))
        else:
            split = self.query(db, 'INSERT INTO destination_splits(line_id,site_id,quantity) VALUES(?,?,?)',
                               (line, site, quantity)).lastrowid
        return {'id': split}

    def note_entry(self, db, order):
        notes = self.rows(db, """SELECT n.body,n.recorded_on,s.name AS staff FROM order_notes n
                                 LEFT JOIN staff s ON s.id=n.staff_id WHERE n.order_id=?
                                 ORDER BY n.recorded_on,n.id""", (order,))
        staff = self.rows(db, "SELECT id,name FROM staff WHERE active=1 AND department='sales' ORDER BY id")
        return {'notes': notes, 'staff': staff}

    def add_order_note(self, db, order, data):
        staff = int(data.get('staff', 0))
        body = data.get('body')
        if not isinstance(body, str) or not body.strip():
            raise ValueError('メモを入力してください')
        body = body.strip()
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM orders WHERE id=?', (order,)).fetchone():
            raise LookupError('受注が見つかりません')
        if not self.query(db, "SELECT 1 FROM staff WHERE id=? AND department='sales' AND active=1",
                          (staff,)).fetchone():
            raise ValueError('在籍中の担当者を選択してください')
        note = self.query(db, """INSERT INTO order_notes(order_id,staff_id,body,recorded_on)
                                  VALUES(?,?,?,CURRENT_TIMESTAMP)""", (order,staff,body)).lastrowid
        return {'id': note}

    def create_order(self, db, data):
        title = str(data.get('title', ''))
        if not title.strip():
            raise ValueError('件名を入力してください')
        customer = int(data.get('customer', 0))
        product = int(data.get('product', 0))
        raw_quantity = data.get('quantity')
        if isinstance(raw_quantity, str):
            try:
                raw_quantity = int(raw_quantity)
            except ValueError:
                raw_quantity = None
        if type(raw_quantity) is not int or not 0 < raw_quantity <= 2**63 - 1:
            raise ValueError('数量は1以上の整数で入力してください')
        quantity = raw_quantity
        payment_days = self.parse_payment_days(data.get('payment_days', 0))
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM products WHERE id=? AND active=1', (product,)).fetchone():
            raise ValueError('現在取り扱っている商品を選択してください')
        site = self.query(db, 'SELECT id FROM sites WHERE customer_id=? ORDER BY id LIMIT 1', (customer,)).fetchone()
        if not site:
            raise ValueError('取引先の納品先がありません')
        number = 'ORD-' + uuid.uuid4().hex[:8].upper()
        order = self.query(db, """INSERT INTO orders(number,customer_id,title,due_on,site_id,payment_days)
                                  VALUES(?,?,?,?,?,?)""",
                           (number, customer, title, str(data.get('due_on', '')), site['id'],
                            payment_days)).lastrowid
        line = self.query(db, """INSERT INTO order_lines(order_id,product_id,label,quantity)
                                 VALUES(?,?,?,?)""", (order, product, title, quantity)).lastrowid
        revision = self.query(db, 'INSERT INTO revisions(order_id,version,reason) VALUES(?,1,?)',
                              (order, '初版')).lastrowid
        self.query(db, 'INSERT INTO revision_lines(revision_id,line_id,quantity) VALUES(?,?,?)',
                   (revision, line, quantity))
        self.query(db, 'INSERT INTO order_events(order_id,state) VALUES(?,?)', (order,'draft'))
        return {'id': order, 'number': number}

    def update_payment_days(self, db, order_id, data):
        payment_days = self.parse_payment_days(data.get('payment_days'))
        updated = self.query(db, 'UPDATE orders SET payment_days=? WHERE id=?',
                             (payment_days, order_id))
        if not updated.rowcount:
            raise LookupError('受注が見つかりません')
        return {'id': order_id, 'payment_days': payment_days}

    def order_payments(self, db, order):
        invoices = self.rows(db, """SELECT id,number,status FROM invoices WHERE order_id=? ORDER BY id""", (order,))
        payments = self.rows(db, """SELECT p.paid_on,p.amount,i.number FROM payments p
                                    JOIN invoices i ON i.id=p.invoice_id
                                    WHERE i.order_id=? ORDER BY p.paid_on,p.id""", (order,))
        return {'invoices': invoices, 'payments': payments}

    def add_payment(self, db, order, data):
        invoice = int(data.get('invoice', 0))
        amount = data.get('amount')
        if type(amount) is not int and not (isinstance(amount, str) and re.fullmatch(r'[0-9]+', amount)):
            raise ValueError('入金額は1以上の整数で入力してください')
        amount = int(amount)
        if not 1 <= amount <= 2**63-1:
            raise ValueError('入金額は1以上の整数で入力してください')
        paid_on = data.get('paid_on')
        if not isinstance(paid_on, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', paid_on):
            raise ValueError('入金日を入力してください')
        try:
            date.fromisoformat(paid_on)
        except ValueError:
            raise ValueError('入金日を入力してください') from None
        db.execute('BEGIN IMMEDIATE')
        detail = self.query(db, """
            SELECT i.status,
                   COALESCE((SELECT SUM(l.amount) FROM invoice_lines l WHERE l.invoice_id=i.id),0) AS billed,
                   COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.invoice_id=i.id),0) AS paid
            FROM invoices i WHERE i.id=? AND i.order_id=?
        """, (invoice,order)).fetchone()
        if not detail:
            raise LookupError('この受注の請求が見つかりません')
        if detail['status'] in ('draft', 'cancelled', 'voided'):
            raise ValueError('発行済みの請求を選択してください')
        if amount > detail['billed'] - detail['paid']:
            raise ValueError('入金額が未入金額を超えています')
        payment = self.query(db, 'INSERT INTO payments(invoice_id,paid_on,amount) VALUES(?,?,?)',
                             (invoice,paid_on,amount)).lastrowid
        return {'id': payment}

    def confirm_order(self, db, order_id):
        order = self.query(db, 'SELECT * FROM orders WHERE id=?', (order_id,)).fetchone()
        if not order:
            raise LookupError('受注が見つかりません')
        if order['status'] != 'draft':
            raise ValueError('確定できるのは下書きだけです')
        self.query(db, "UPDATE orders SET status='confirmed' WHERE id=?", (order_id,))
        self.query(db, 'UPDATE revisions SET approved_at=CURRENT_TIMESTAMP WHERE order_id=? AND version=1', (order_id,))
        self.query(db, 'INSERT INTO order_events(order_id,state) VALUES(?,?)', (order_id,'confirmed'))
        job = self.query(db, 'INSERT INTO jobs(number,title,due_on) VALUES(?,?,?)',
                         ('JOB-' + order['number'][4:], order['title'], order['due_on'])).lastrowid
        self.query(db, 'INSERT INTO job_lines SELECT ?,id,quantity FROM order_lines WHERE order_id=?', (job, order_id))
        self.query(db, 'INSERT INTO job_events(job_id,state) VALUES(?,?)', (job,'queued'))
        return {'job_id': job}

    def order_holds(self, db, order):
        return self.rows(db, """SELECT id,reason,opened_on,released_on
                                FROM order_holds WHERE order_id=? ORDER BY opened_on,id""", (order,))

    def release_order_hold(self, db, order, data):
        hold = int(data.get('hold', 0))
        updated = self.query(db, """
            UPDATE order_holds SET released_on=date('now','+9 hours')
            WHERE id=? AND order_id=? AND (released_on IS NULL OR released_on='')
        """, (hold,order))
        if not updated.rowcount:
            record = self.query(db, 'SELECT released_on FROM order_holds WHERE id=? AND order_id=?',
                                (hold,order)).fetchone()
            if not record:
                raise LookupError('この受注の保留が見つかりません')
            raise ValueError('この保留はすでに解除されています')
        record = self.query(db, 'SELECT released_on FROM order_holds WHERE id=?', (hold,)).fetchone()
        return {'id': hold, 'released_on': record['released_on']}

    def reserve_material(self, db, job, data):
        lot = int(data.get('lot', 0))
        quantity = positive_quantity(data.get('quantity'))
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM jobs WHERE id=?', (job,)).fetchone():
            raise LookupError('作業指示が見つかりません')
        if not self.query(db, 'SELECT 1 FROM inventory_lots WHERE id=?', (lot,)).fetchone():
            raise LookupError('入荷のまとまりが見つかりません')
        updated = self.query(db, """UPDATE inventory_lots SET remaining=remaining-?
                                    WHERE id=? AND remaining>=?""", (quantity, lot, quantity))
        if not updated.rowcount:
            raise ValueError('取り置き数がこの入荷のまとまりの残数を超えています')
        reservation = self.query(db, """INSERT INTO material_allocations(job_id,lot_id,quantity)
                                        VALUES(?,?,?)""", (job, lot, quantity)).lastrowid
        return {'id': reservation}

    def order_status_history(self, db, order):
        return self.rows(db, """SELECT state,created_at FROM order_events WHERE order_id=?
                                ORDER BY created_at,id""", (order,))

    def step_runs(self, db, job):
        steps = self.rows(db, """SELECT s.id,s.sequence,p.name AS process FROM process_steps s
                                 LEFT JOIN process_types p ON p.id=s.process_id
                                 WHERE s.job_id=? ORDER BY s.sequence IS NULL,s.sequence,s.id""", (job,))
        runs = self.rows(db, """SELECT r.*,p.name AS process,t.name AS staff FROM step_runs r
                                JOIN process_steps s ON s.id=r.step_id
                                LEFT JOIN process_types p ON p.id=s.process_id
                                LEFT JOIN staff t ON t.id=r.staff_id WHERE s.job_id=? ORDER BY r.id""", (job,))
        return {'steps': steps, 'runs': runs}

    def add_step_run(self, db, job, data):
        step = int(data.get('step', 0))
        staff = int(data.get('staff', 0))
        good_count = data.get('good_count')
        if type(good_count) is not int and not (isinstance(good_count, str) and re.fullmatch(r'[0-9]+', good_count)):
            raise ValueError('良品数は0以上の整数で入力してください')
        good_count = int(good_count)
        if not 0 <= good_count <= 2**63-1:
            raise ValueError('良品数は0以上の整数で入力してください')
        moments = []
        for field in ('started_on', 'ended_on'):
            value = data.get(field)
            if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}', value):
                raise ValueError('開始日時と終了日時を入力してください')
            try:
                moments.append(datetime.fromisoformat(value))
            except ValueError:
                raise ValueError('開始日時と終了日時を確認してください') from None
        start, end = moments
        if end < start:
            raise ValueError('終了日時は開始日時以降を指定してください')
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM process_steps WHERE id=? AND job_id=?', (step,job)).fetchone():
            raise LookupError('この作業の工程が見つかりません')
        if not self.query(db, "SELECT 1 FROM staff WHERE id=? AND department='production' AND active=1",
                          (staff,)).fetchone():
            raise ValueError('在籍中の担当者を選択してください')
        run = self.query(db, """INSERT INTO step_runs(step_id,staff_id,started_on,ended_on,good_count)
                                 VALUES(?,?,?,?,?)""", (step,staff,start.isoformat(timespec='minutes'),
                                                        end.isoformat(timespec='minutes'),good_count)).lastrowid
        return {'id': run}

    def request_due_change(self, db, order, data):
        due_on = data.get('due_on')
        if not isinstance(due_on, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', due_on):
            raise ValueError('変更後の納期を入力してください')
        try:
            date.fromisoformat(due_on)
        except ValueError:
            raise ValueError('変更後の納期を入力してください') from None
        db.execute('BEGIN IMMEDIATE')
        original = self.query(db, 'SELECT due_on,status FROM orders WHERE id=?', (order,)).fetchone()
        if not original:
            raise LookupError('受注が見つかりません')
        if original['status'] != 'confirmed':
            raise ValueError('確定済みの受注を選択してください')
        if original['due_on'] == due_on:
            raise ValueError('変更前と異なる納期を入力してください')
        jobs = self.rows(db, """
            SELECT DISTINCT j.id FROM jobs j JOIN job_lines jl ON jl.job_id=j.id
            JOIN order_lines l ON l.id=jl.line_id WHERE l.order_id=? AND j.status='in_progress'
        """, (order,))
        if not jobs:
            raise ValueError('着手済みの作業がある受注を選択してください')
        self.query(db, 'UPDATE orders SET due_on=? WHERE id=?', (due_on,order))
        for job in jobs:
            pending = self.query(db, """
                SELECT id,previous_due_on FROM job_due_changes
                WHERE job_id=? AND order_id=? AND acknowledged_at IS NULL AND superseded_at IS NULL
            """, (job['id'],order)).fetchone()
            previous = original['due_on']
            if pending:
                previous = pending['previous_due_on']
                self.query(db, 'UPDATE job_due_changes SET superseded_at=CURRENT_TIMESTAMP WHERE id=?',
                           (pending['id'],))
            self.query(db, """
                INSERT INTO job_due_changes(job_id,order_id,previous_due_on,requested_due_on) VALUES(?,?,?,?)
            """, (job['id'],order,previous,due_on))
        return {'id': order, 'job_count': len(jobs)}

    def due_changes(self, db, job):
        return self.rows(db, """
            SELECT c.id,o.number,c.previous_due_on,c.requested_due_on,c.requested_at
            FROM job_due_changes c JOIN orders o ON o.id=c.order_id
            WHERE c.job_id=? AND c.acknowledged_at IS NULL AND c.superseded_at IS NULL ORDER BY c.id
        """, (job,))

    def acknowledge_due_change(self, db, job, data):
        change = int(data.get('change', 0))
        db.execute('BEGIN IMMEDIATE')
        saved = self.query(db, """
            UPDATE job_due_changes SET acknowledged_at=CURRENT_TIMESTAMP
            WHERE id=? AND job_id=? AND acknowledged_at IS NULL AND superseded_at IS NULL
        """, (change,job))
        if not saved.rowcount:
            raise ValueError('確認待ちの納期変更が見つかりません')
        self.query(db, """
            UPDATE jobs SET due_on=(
                SELECT MIN(NULLIF(CASE WHEN pending.id IS NULL THEN o.due_on
                                      ELSE pending.previous_due_on END,''))
                FROM job_lines jl JOIN order_lines l ON l.id=jl.line_id
                JOIN orders o ON o.id=l.order_id
                LEFT JOIN job_due_changes pending ON pending.job_id=jl.job_id AND pending.order_id=o.id
                    AND pending.acknowledged_at IS NULL AND pending.superseded_at IS NULL
                WHERE jl.job_id=jobs.id AND o.status='confirmed'
            ) WHERE id=?
        """, (job,))
        return {'id': change}

    def assign(self, db, job, data):
        legacy = 'status' not in data
        status = data.get('status', 'in_progress')
        if status not in ('queued', 'in_progress', 'done'):
            raise ValueError('作業状態を選択してください')
        owner = data.get('owner')
        if not legacy and owner in (None, ''):
            owner = None
        elif type(owner) is int or (isinstance(owner, str) and re.fullmatch(r'[0-9]+', owner)):
            owner = int(owner)
            if not 1 <= owner <= 2**63-1:
                raise ValueError('在籍中の制作担当者を選択してください')
        else:
            raise ValueError('在籍中の制作担当者を選択してください')
        db.execute('BEGIN IMMEDIATE')
        current = self.query(db, 'SELECT owner_id,status FROM jobs WHERE id=?', (job,)).fetchone()
        if not current:
            raise LookupError('作業指示が見つかりません')
        if owner is not None and (legacy or owner != current['owner_id']):
            if not self.query(db, "SELECT 1 FROM staff WHERE id=? AND department='production' AND active=1",
                              (owner,)).fetchone():
                raise ValueError('在籍中の制作担当者を選択してください')
        if status in ('in_progress', 'done'):
            # A line is unreviewed when its latest artwork file has no review yet.
            unreviewed = self.query(db, """
                SELECT l.label,f.filename
                FROM job_lines jl
                JOIN order_lines l ON l.id=jl.line_id
                JOIN artwork_files f ON f.id=(SELECT id FROM artwork_files WHERE line_id=jl.line_id
                                              ORDER BY submitted_at DESC,id DESC LIMIT 1)
                WHERE jl.job_id=? AND NOT EXISTS (SELECT 1 FROM artwork_reviews r WHERE r.file_id=f.id)
                ORDER BY l.id LIMIT 1
            """, (job,)).fetchone()
            if unreviewed:
                raise ValueError(f'明細「{unreviewed["label"]}」の最新の入稿データ（{unreviewed["filename"]}）が'
                                 '未審査のため、制作に着手できません。審査を登録してから担当を割り当ててください')
        if owner != current['owner_id'] or status != current['status']:
            self.query(db, 'UPDATE jobs SET owner_id=?,status=? WHERE id=?', (owner,status,job))
            self.query(db, 'INSERT INTO job_events(job_id,state) VALUES(?,?)', (job,status))
        return {'id': job}

    def quality_findings(self, db, job):
        return self.rows(db, """
            SELECT f.id,f.finding,f.resolution,p.name AS process,r.started_on
            FROM quality_findings f JOIN quality_checks c ON c.id=f.check_id
            JOIN step_runs r ON r.id=c.run_id JOIN process_steps s ON s.id=r.step_id
            LEFT JOIN process_types p ON p.id=s.process_id
            WHERE s.job_id=? ORDER BY s.sequence,r.id,f.id
        """, (job,))

    def append_quality_resolution(self, db, job, data):
        finding = int(data.get('finding', 0))
        resolution = data.get('resolution')
        if not isinstance(resolution, str) or not resolution.strip():
            raise ValueError('対応内容を入力してください')
        resolution = resolution.strip()
        updated = self.query(db, """
            UPDATE quality_findings
            SET resolution=CASE WHEN resolution IS NULL OR TRIM(resolution)=''
                                THEN ? ELSE resolution || char(10) || ? END
            WHERE id=? AND EXISTS (
                SELECT 1 FROM quality_checks c JOIN step_runs r ON r.id=c.run_id
                JOIN process_steps s ON s.id=r.step_id
                WHERE c.id=quality_findings.check_id AND s.job_id=?
            )
        """, (resolution,resolution,finding,job))
        if not updated.rowcount:
            raise LookupError('この作業の検品指摘が見つかりません')
        return {'id': finding}

    def record_quality_check(self, db, job, data):
        run = int(data.get('run', 0))
        inspected, rejected = (data.get(field) for field in ('inspected', 'rejected'))
        if any(type(value) is not int and not (
                isinstance(value, str) and re.fullmatch(r'[0-9]+', value))
               for value in (inspected, rejected)):
            raise ValueError('検品数と不良数は整数を入力してください')
        inspected, rejected = int(inspected), int(rejected)
        if not 1 <= inspected <= 2**63-1 or rejected < 0:
            raise ValueError('検品数は1以上、不良数は0以上の有効な整数を入力してください')
        if rejected > inspected:
            raise ValueError('不良数は検品数以下にしてください')
        outcome = data.get('outcome')
        if outcome not in ('passed', 'failed'):
            raise ValueError('検品結果を選択してください')
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, """SELECT 1 FROM step_runs r JOIN process_steps s ON s.id=r.step_id
                                 WHERE r.id=? AND s.job_id=?""", (run, job)).fetchone():
            raise LookupError('この作業の工程実績が見つかりません')
        check = self.query(db, """INSERT INTO quality_checks(run_id,outcome,inspected,rejected)
                                   VALUES(?,?,?,?)""", (run, outcome, inspected, rejected)).lastrowid
        return {'id': check}

    def add_order_tag(self, db, order, data):
        label = data.get('label')
        if not isinstance(label, str) or not label.strip():
            raise ValueError('タグ名を入力してください')
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, 'SELECT 1 FROM orders WHERE id=?', (order,)).fetchone():
            raise LookupError('受注が見つかりません')
        tag = self.query(db, 'INSERT INTO order_tags(order_id,label) VALUES(?,?)',
                         (order, label.strip())).lastrowid
        return {'id': tag}

    def deliver(self, db, data):
        job = int(data.get('job', 0))
        line = int(data.get('line', 0))
        quantity = positive_quantity(data.get('quantity'), '納品数')
        site = int(data.get('site', 0))
        shipped_on = str(data.get('shipped_on', ''))
        tracking = str(data.get('tracking', ''))
        request_key = data.get('request_key')
        if not isinstance(request_key, str) or not request_key.strip():
            raise ValueError('納品リクエストキーを指定してください')

        # Serialize the duplicate and remaining-quantity checks with the insert.
        db.execute('BEGIN IMMEDIATE')
        existing = self.query(db, """SELECT s.id,s.job_id,s.site_id,s.shipped_on,s.tracking,
                                             sl.line_id,sl.quantity
                                      FROM shipments s JOIN shipment_lines sl ON sl.shipment_id=s.id
                                      WHERE s.request_key=? ORDER BY s.id LIMIT 1""", (request_key,)).fetchone()
        if existing:
            if tuple(existing)[1:] != (job, site, shipped_on, tracking, line, quantity):
                raise ValueError('同じ納品リクエストキーが異なる入力で使われています')
            return {'id': existing['id']}

        allocation = self.query(db, """
            SELECT jl.allocated,o.customer_id,o.status AS order_status,
                   COALESCE((SELECT rl.quantity FROM revision_lines rl
                             JOIN approved_revisions r ON r.id=rl.revision_id
                             WHERE rl.line_id=l.id AND r.order_id=l.order_id
                             ORDER BY r.version DESC LIMIT 1),l.quantity) AS ordered
            FROM job_lines jl
            JOIN order_lines l ON l.id=jl.line_id
            JOIN orders o ON o.id=l.order_id
            WHERE jl.job_id=? AND jl.line_id=?
        """, (job,line)).fetchone()
        if not allocation:
            raise ValueError('作業対象の明細を指定してください')
        if allocation['order_status'] == 'cancelled':
            raise ValueError('取消済みの受注には納品を登録できません')
        if not self.query(db, 'SELECT 1 FROM sites WHERE id=? AND customer_id=?',
                          (site, allocation['customer_id'])).fetchone():
            raise ValueError('受注の取引先に属する納品先を指定してください')

        delivered = self.query(db, f"""
            SELECT COALESCE(SUM({NET_SHIPMENT_QUANTITY}),0) AS order_total,
                   COALESCE(SUM(CASE WHEN s.job_id=? THEN {NET_SHIPMENT_QUANTITY} ELSE 0 END),0) AS job_total
            FROM shipment_lines sl JOIN shipments s ON s.id=sl.shipment_id
            WHERE sl.line_id=? AND s.voided_at IS NULL
        """, (job,line)).fetchone()
        if (allocation['allocated'] is None or allocation['ordered'] is None
                or delivered['job_total'] + quantity > allocation['allocated']
                or delivered['order_total'] + quantity > allocation['ordered']):
            raise ValueError('納品数が作業指示または受注の残数を超えています')

        shipment = self.query(db, """INSERT INTO shipments(job_id,site_id,shipped_on,tracking,request_key)
                                     VALUES(?,?,?,?,?)""",
                              (job, site, shipped_on, tracking, request_key)).lastrowid
        self.query(db, 'INSERT INTO shipment_lines(shipment_id,line_id,quantity) VALUES(?,?,?)',
                   (shipment,line,quantity))
        return {'id': shipment}

    def create_shift(self, db, data):
        staff = int(data.get('staff', 0))
        work_on = str(data.get('work_on', ''))
        starts_at = str(data.get('starts_at', ''))
        ends_at = str(data.get('ends_at', ''))
        # Times are compared as zero-padded strings, matching the stored format.
        try:
            for value, pattern, layout in ((work_on, r'\d{4}-\d{2}-\d{2}', '%Y-%m-%d'),
                                           (starts_at, r'\d{2}:\d{2}', '%H:%M'),
                                           (ends_at, r'\d{2}:\d{2}', '%H:%M')):
                if not re.fullmatch(pattern, value):
                    raise ValueError
                datetime.strptime(value, layout)
        except ValueError:
            raise ValueError('勤務日と開始・終了時刻を正しく入力してください') from None
        if starts_at >= ends_at:
            raise ValueError('終了時刻は開始時刻より後にしてください')

        # Serialize the overlap check with the insert.
        db.execute('BEGIN IMMEDIATE')
        if not self.query(db, "SELECT 1 FROM staff WHERE id=? AND department='production'",
                          (staff,)).fetchone():
            raise ValueError('制作管理部の担当者を指定してください')
        overlap = self.query(db, """SELECT starts_at,ends_at FROM staff_shifts
                                    WHERE staff_id=? AND work_on=? AND starts_at<? AND ends_at>?
                                    ORDER BY starts_at,id LIMIT 1""",
                             (staff, work_on, ends_at, starts_at)).fetchone()
        if overlap:
            raise ValueError(f'{work_on} {overlap["starts_at"]}〜{overlap["ends_at"]} の勤務予定と'
                             '時間が重なるため登録できません')
        shift = self.query(db, """INSERT INTO staff_shifts(staff_id,work_on,starts_at,ends_at)
                                  VALUES(?,?,?,?)""", (staff, work_on, starts_at, ends_at)).lastrowid
        return {'id': shift}

    def shipment_receipts(self, db, job):
        return self.rows(db, """SELECT s.id,s.shipped_on,s.tracking,t.label AS site,r.received_on,r.status
                                FROM shipments s LEFT JOIN sites t ON t.id=s.site_id
                                LEFT JOIN shipment_receipts r ON r.shipment_id=s.id
                                WHERE s.job_id=? AND s.voided_at IS NULL ORDER BY s.shipped_on,s.id""", (job,))

    def save_shipment_receipt(self, db, job, data):
        shipment_id = int(data.get('shipment', 0))
        status = data.get('status')
        if status not in ('not_received', 'partial', 'received'):
            raise ValueError('受領状態を選択してください')
        received_on = data.get('received_on') or None
        if status == 'not_received' and received_on is not None:
            raise ValueError('未受領の場合は受領日を空欄にしてください')
        if status != 'not_received':
            if not isinstance(received_on, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', received_on):
                raise ValueError('受領日を入力してください')
            try:
                date.fromisoformat(received_on)
            except ValueError:
                raise ValueError('受領日を確認してください') from None
        db.execute('BEGIN IMMEDIATE')
        shipment = self.query(db, 'SELECT shipped_on,voided_at FROM shipments WHERE id=? AND job_id=?',
                              (shipment_id,job)).fetchone()
        if not shipment:
            raise LookupError('この作業の出荷が見つかりません')
        if shipment['voided_at'] is not None:
            raise ValueError('取消済みの出荷には受領を登録できません')
        if received_on and shipment['shipped_on'] and received_on < shipment['shipped_on'][:10]:
            raise ValueError('受領日は出荷日以降を指定してください')
        self.query(db, """INSERT INTO shipment_receipts(shipment_id,received_on,status) VALUES(?,?,?)
                          ON CONFLICT(shipment_id) DO UPDATE SET received_on=excluded.received_on,
                                                              status=excluded.status""",
                   (shipment_id,received_on,status))
        return {'id': shipment_id}

    def void_shipment(self, db, shipment):
        updated = self.query(db, """UPDATE shipments SET voided_at=CURRENT_TIMESTAMP
                                    WHERE id=? AND voided_at IS NULL""", (shipment,))
        if not updated.rowcount:
            if not self.query(db, 'SELECT 1 FROM shipments WHERE id=?', (shipment,)).fetchone():
                raise LookupError('出荷が見つかりません')
            raise ValueError('この出荷はすでに取り消されています')
        self.query(db, """INSERT INTO shipment_events(shipment_id,event,occurred_on)
                          SELECT id,'voided',voided_at FROM shipments WHERE id=?""", (shipment,))
        return {'id': shipment}


def positive_quantity(value, label='取り置き数'):
    if type(value) is not int and not (isinstance(value, str) and re.fullmatch(r'[0-9]+', value)):
        raise ValueError(f'{label}は1以上の整数を指定してください')
    quantity = int(value)
    if not 1 <= quantity <= 2**63-1:
        raise ValueError(f'{label}は1以上の有効な整数を指定してください')
    return quantity


def ensure_order_tag_uniqueness(db):
    duplicate = """EXISTS (SELECT 1 FROM order_tags
                           WHERE order_id=NEW.order_id AND label=NEW.label COLLATE BINARY
                             AND rowid IS NOT NEW.rowid)"""
    # Keep existing records, including databases that already contain duplicates.
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS reject_duplicate_order_tag_insert
                   AFTER INSERT ON order_tags WHEN {duplicate}
                   BEGIN SELECT RAISE(ABORT, 'このタグはすでに登録されています'); END""")
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS reject_duplicate_order_tag_update
                   AFTER UPDATE OF order_id,label ON order_tags
                   WHEN (NEW.order_id IS NOT OLD.order_id OR NEW.label IS NOT OLD.label)
                     AND {duplicate}
                   BEGIN SELECT RAISE(ABORT, 'このタグはすでに登録されています'); END""")
    db.execute('DROP INDEX IF EXISTS idx_order_tags_order_label')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--open', action='store_true', help='ブラウザでトップ画面を開く')
    args = parser.parse_args()
    if not DB.is_file():
        parser.error('server.py と同じフォルダに company.sqlite が必要です')
    with closing(sqlite3.connect(DB.as_uri() + '?mode=rw', uri=True)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in db.execute('PRAGMA table_info(orders)')}
            if 'payment_days' not in columns:
                db.execute("""ALTER TABLE orders ADD COLUMN payment_days
                              INTEGER NOT NULL DEFAULT 0 CHECK(payment_days >= 0)""")
            ensure_order_tag_uniqueness(db)
    logging.basicConfig(filename=ROOT / 'sql.log', encoding='utf-8', level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    with closing(sqlite3.connect(DB.as_uri() + '?mode=rw', uri=True)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            columns = db.execute('PRAGMA table_info(customer_terms)')
            if not any(column[1] == 'billing_closing_day' for column in columns):
                db.execute('ALTER TABLE customer_terms ADD COLUMN billing_closing_day TEXT')
            db.execute("""CREATE TABLE IF NOT EXISTS shipment_receipts (
                            shipment_id INTEGER PRIMARY KEY REFERENCES shipments,
                            received_on TEXT, status TEXT NOT NULL
                          )""")
    handler = partial(Handler, directory=str(ROOT / 'web'))
    with closing(sqlite3.connect(DB.as_uri() + '?mode=rw', uri=True)) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""CREATE TABLE IF NOT EXISTS job_due_changes (
                            id INTEGER PRIMARY KEY,
                            job_id INTEGER NOT NULL REFERENCES jobs,
                            order_id INTEGER NOT NULL REFERENCES orders,
                            previous_due_on TEXT,
                            requested_due_on TEXT NOT NULL,
                            requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            acknowledged_at TEXT, superseded_at TEXT
                          )""")
    with ThreadingHTTPServer(('127.0.0.1', args.port), handler) as server:
        with closing(sqlite3.connect(DB.as_uri() + '?mode=rw', uri=True)) as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("""CREATE TABLE IF NOT EXISTS job_owner_changes (
                                id INTEGER PRIMARY KEY,
                                job_id INTEGER NOT NULL REFERENCES jobs,
                                old_owner_id INTEGER REFERENCES staff, new_owner_id INTEGER REFERENCES staff,
                                changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                              )""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS record_job_owner_change
                                AFTER UPDATE OF owner_id ON jobs
                                WHEN NEW.owner_id IS NOT OLD.owner_id BEGIN
                                  INSERT INTO job_owner_changes(job_id,old_owner_id,new_owner_id)
                                  VALUES(NEW.id,OLD.owner_id,NEW.owner_id);
                                END""")
        server.sql_logging = True
        url = f'http://127.0.0.1:{server.server_port}/'
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__ == '__main__':
    main()
