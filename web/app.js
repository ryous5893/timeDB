const sales = location.pathname.startsWith('/sales/');
const endpoint = sales ? '/api/sales/orders' : '/api/production/jobs';
const el = (id) => document.getElementById(id);
let current;
let master;

async function request(path, data) {
    const options = data === undefined ? {} : {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
    };
    const result = await fetch(path, options);
    const json = await result.json();
    if (!result.ok) throw new Error(json.error);
    return json;
}

function options(form, key, items, label = 'name') {
    form.elements[key].replaceChildren(...items.map(item => new Option(item[label], item.id)));
}

function table(target, headers, rows) {
    const node = document.createElement('table');
    const header = node.createTHead().insertRow();
    for (const name of headers) {
        const cell = document.createElement('th');
        cell.textContent = name;
        header.append(cell);
    }
    const body = node.createTBody();
    for (const values of rows) {
        const row = body.insertRow();
        for (const value of values) {
            const cell = row.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = value ?? '—';
        }
    }
    target.replaceChildren(node);
}

let staffOnDutyRequest = 0;
async function showStaffOnDuty() {
    const {on} = Object.fromEntries(new FormData(el('duty-filter')));
    const target = el('duty-list');
    const requestId = ++staffOnDutyRequest;
    target.replaceChildren();
    const shifts = await request('/api/production/staff-on-duty?' + new URLSearchParams({on}));
    if (requestId !== staffOnDutyRequest) return;
    if (!shifts.length) {
        target.textContent = 'この日の出勤者はいません';
        return;
    }
    table(target, ['担当者', '出勤日', '開始', '終了'], shifts.map(shift =>
        [shift.name, shift.work_on, shift.starts_at, shift.ends_at]));
}

async function showOutsourcing(detailPath, job) {
    const target = el('outsourcing');
    target.replaceChildren();
    const orders = await request(detailPath + '/outsourcing');
    if (current?.id !== job.id) return;
    if (!orders.length) {
        target.textContent = '外注はありません';
        return;
    }
    const outsourcingStates = {sent: '外注中', returned: '返却済み'};
    table(target, ['外注先', '外注内容', '外注番号', '発注日', '戻り予定日', '状態'], orders.map(order =>
        [order.vendor, order.service, order.reference, order.ordered_on, order.promised_on,
         outsourcingStates[order.state] ?? order.state]));
}

async function showShipmentReceipts(detailPath, row) {
    const form = el('shipment-receipt');
    const target = el('shipment-receipts');
    const button = form.querySelector('button');
    button.disabled = true;
    target.replaceChildren();
    const shipments = await request(detailPath + '/receipts');
    if (current !== row) return;
    const labels = {not_received: '未受領', partial: '一部受領', received: '受領済み'};
    options(form, 'shipment', shipments.map(item => ({
        id: item.id, name: [item.shipped_on, item.site, item.tracking, '#' + item.id].filter(Boolean).join(' / ')
    })));
    function updateDateInput() {
        const received = form.elements.status.value !== 'not_received';
        form.elements.received_on.required = received;
        form.elements.received_on.disabled = !received;
        if (!received) form.elements.received_on.value = '';
    }
    const applyShipment = () => {
        const item = shipments.find(shipment => shipment.id === Number(form.elements.shipment.value));
        form.elements.status.value = item?.status ?? 'not_received';
        form.elements.received_on.value = item?.received_on ?? '';
        updateDateInput();
    };
    form.elements.shipment.onchange = applyShipment;
    form.elements.status.onchange = updateDateInput;
    applyShipment();
    button.disabled = !shipments.length;
    if (!shipments.length) {
        target.textContent = '受領を登録できる出荷はありません';
        return;
    }
    table(target, ['出荷日', '納品先', '追跡番号', '受領状態', '受領日'], shipments.map(item =>
        [item.shipped_on, item.site, item.tracking, labels[item.status ?? 'not_received'], item.received_on]));
}

async function showShipmentCancellations(detailPath, job) {
    const target = el('shipment-cancellations');
    target.replaceChildren();
    const shipments = await request(detailPath + '/shipments');
    if (current?.id !== job.id) return;
    if (!shipments.length) {
        target.textContent = '出荷履歴はありません';
        return;
    }
    table(target, ['納品日', '納品先', '追跡番号', '状態', '操作'], shipments.map(shipment => {
        const button = document.createElement('button');
        button.textContent = '出荷を取り消す';
        button.disabled = shipment.voided_at !== null;
        button.onclick = run(async () => {
            if (!window.confirm('この出荷を取り消しますか？')) return;
            button.disabled = true;
            try {
                await request('/api/production/shipments/' + shipment.id + '/void', {});
                el('message').textContent = '出荷を取り消しました';
                await refresh();
            } finally {
                if (button.isConnected) button.disabled = false;
            }
        });
        return [shipment.shipped_on, shipment.site, shipment.tracking,
            shipment.voided_at ?? '出荷済み', shipment.voided_at ? '取消済み' : button];
    }));
}

async function showStepMachines(detailPath, job) {
    const target = el('step-machines');
    target.hidden = true;
    const steps = await request(detailPath + '/step-machines');
    if (current?.id !== job.id) return;
    if (steps.length) {
        table(target, ['作業順', '工程', '設備名'], steps.map(step =>
            [step.sequence ?? '未設定', step.process, step.machine ?? '未割当']));
    } else {
        target.textContent = '工程はありません';
    }
    target.hidden = false;
}

async function showQualityFindings(detailPath, row) {
    const form = el('append-quality-resolution');
    const target = el('quality-findings');
    form.querySelector('button').disabled = true;
    target.replaceChildren();
    const findings = await request(detailPath + '/quality-findings');
    if (current !== row) return;
    options(form, 'finding', findings.map(item => ({id: item.id, name: '#' + item.id + ' ' + item.finding})));
    form.querySelector('button').disabled = !findings.length;
    table(target, ['工程', '実績の開始', '指摘', '対応内容'], findings.map(item => {
        const resolution = document.createElement('span');
        resolution.style.whiteSpace = 'pre-wrap';
        resolution.textContent = item.resolution || '—';
        return [item.process, item.started_on, item.finding, resolution];
    }));
}

async function showFailedCheckFindings(detailPath, job) {
    const target = el('failed-check-findings');
    target.replaceChildren();
    const rows = await request(detailPath + '/failed-check-findings');
    if (current?.id !== job.id) return;
    if (!rows.length) {
        target.textContent = '不合格の検品実績はありません';
        return;
    }
    table(target, ['工程', '実績の開始', '実績の終了', '検品数', '不良数', '指摘'], rows.map(row =>
        [row.process, row.started_on, row.ended_on, row.inspected, row.rejected, row.finding ?? '指摘なし']));
}

async function showQualityRuns(detailPath, job) {
    const form = el('quality-check');
    const button = form.querySelector('button');
    button.disabled = true;
    const runs = await request(detailPath + '/quality-checks');
    if (current?.id !== job.id) return;
    options(form, 'run', runs.map(run => ({
        id: run.id, name: `${run.process ?? '工程'} #${run.id}（${run.started_on ?? '—'}〜${run.ended_on ?? '—'}）`
    })));
    button.disabled = !runs.length;
    el('quality-check-status').hidden = Boolean(runs.length);
}

const states = {draft:'下書き',confirmed:'確定',cancelled:'取消',queued:'着手待ち',in_progress:'作業中',done:'完了'};

let machineStepsRequest = 0;
async function showCustomerContacts(detailPath, row) {
    const path = '/api/sales/customers/' + row.customer_id + '/contacts';
    const target = el('customer-contacts');
    target.replaceChildren();
    const entries = await request(path);
    if (current !== row) return;
    table(target, ['連絡先名', 'メールアドレス', '役割'], entries.map(entry =>
        [entry.name, entry.email, entry.role]));
}

async function showMachineSteps() {
    const {machine, on} = Object.fromEntries(new FormData(el('machine-filter')));
    const target = el('machine-step-list');
    const requestId = ++machineStepsRequest;
    target.replaceChildren();
    const steps = await request('/api/production/machine-steps?' + new URLSearchParams({machine, on}));
    if (requestId !== machineStepsRequest) return;
    if (!steps.length) {
        target.textContent = 'この設備・日付の工程はありません';
        return;
    }
    table(target, ['作業指示', '件名', '納期', '順序', '工程', '状態'], steps.map(step =>
        [step.number, step.title, step.due_on, step.sequence, step.process ?? '工程名なし',
         states[step.state] ?? step.state]));
}

async function showDueChanges(detailPath, row) {
    const target = el('job-due-changes');
    target.replaceChildren();
    const changes = await request(detailPath + '/due-changes');
    if (current !== row) return;
    if (!changes.length) {
        target.textContent = '確認待ちの納期変更はありません';
        return;
    }
    table(target, ['受注番号', '変更前', '変更後', '操作'], changes.map(change => {
        const button = document.createElement('button');
        button.textContent = '確認済みにする';
        button.onclick = run(async () => {
            button.disabled = true;
            try {
                await request(detailPath + '/due-changes/acknowledge', {change: change.id});
                await refresh();
            } catch (error) {
                button.disabled = false;
                throw error;
            }
        });
        return [change.number, change.previous_due_on, change.requested_due_on, button];
    }));
}

async function showReturnableLines(detailPath, job) {
    const form = el('return-shipment');
    const button = form.querySelector('button');
    button.disabled = true;
    const lines = await request(detailPath + '/returnable-lines');
    if (current?.id !== job.id) return;
    const eligible = lines.filter(line => line.remaining > 0);
    options(form, 'shipment_line', eligible.map(line => ({
        id: line.id,
        name: [line.shipped_on, line.site, line.tracking, line.label, `返品可能 ${line.remaining}`]
            .filter(Boolean).join(' / ')
    })));
    button.disabled = !eligible.length;
    el('return-status').hidden = Boolean(eligible.length);
}

async function showJobOwnerHistory(detailPath, row) {
    const target = el('job-owner-history');
    target.replaceChildren();
    const history = await request(detailPath + '/owner-history');
    if (current !== row) return;
    if (!history.length) {
        target.textContent = '記録された担当者の変更はありません';
        return;
    }
    table(target, ['日時（UTC）', '変更前', '変更後'], history.map(event =>
        [event.changed_at, event.previous_owner ?? '未割当', event.next_owner ?? '未割当']));
}

async function showInventoryLots(job) {
    const lots = await request('/api/production/inventory-lots');
    if (current?.id !== job.id) return;
    const form = el('reserve-material');
    options(form, 'lot', lots.map(lot => ({
        id: lot.id, name: `${lot.name} ${lot.lot_code}（残数 ${lot.remaining ?? '不明'}）`
    })));
    form.querySelector('button').disabled = !lots.length;
}

async function showStepRuns(detailPath, row) {
    const form = el('add-step-run');
    const target = el('step-runs');
    form.querySelector('button').disabled = true;
    target.replaceChildren();
    const {steps, runs} = await request(detailPath + '/step-runs');
    if (current !== row) return;
    options(form, 'step', steps.map(step => ({
        id: step.id, name: (step.sequence ?? '—') + ' ' + (step.process ?? '工程')
    })));
    options(form, 'staff', master.staff);
    if (master.staff.some(person => person.id === row.owner_id)) form.elements.staff.value = row.owner_id;
    form.querySelector('button').disabled = !steps.length || !master.staff.length;
    table(target, ['工程', '担当', '開始', '終了', '良品数'], runs.map(run =>
        [run.process, run.staff, run.started_on, run.ended_on, run.good_count]));
}

async function show(row) {
    const detailPath = endpoint + '/' + row.id;
    const [items, related, sitePlans, lineJobs, returns] = await Promise.all([
        request(detailPath),
        request(detailPath + (sales ? '/invoices' : '/sites')),
        request(detailPath + '/site-plans'),
        sales ? request(detailPath + '/line-jobs') : [],
        request(detailPath + '/returns')
    ]);
    current = row;
    el('detail').hidden = false;
    el('title').textContent = row.number + ' ' + row.title;
    showReturns(returns);
    const jobLinks = item => {
        const jobs = lineJobs.filter(job => job.line_id === item.id);
        if (!jobs.length) return '未作成';
        const cell = document.createElement('span');
        jobs.forEach((job, index) => {
            if (index) cell.append('、');
            const link = document.createElement('a');
            link.href = '/production/?job=' + job.job_id;
            link.textContent = job.number;
            cell.append(link);
        });
        return cell;
    };
    table(el('lines'), ['明細番号', '明細', sales ? '確定数' : '割当数', '納品済（返品差引後）', '残数', ...(sales ? ['作業指示'] : [])],
        items.map(item => [item.id, item.label, item.quantity, item.delivered, item.quantity - item.delivered,
            ...(sales ? [jobLinks(item)] : [])]));
    showSitePlans(sitePlans);
    if (sales) {
        if (current !== row) return;
        await showDueChangeForm(detailPath, row);
        el('order-due-on').textContent = row.due_on || '未設定';
        if (current !== row) return;
        await showArtworkFileForm(detailPath, row, items);
        el('confirm').disabled = row.status !== 'draft';
        el('payment-days').elements.payment_days.value = row.payment_days ?? 0;
        if (current !== row) return;
        await showCustomerContacts(detailPath, row);
        await showDestinationSplits(detailPath, row, items);
        if (current !== row) return;
        await showArtworkReviews(detailPath, row);
        if (current?.id !== row.id) return;
        if (current !== row) return;
        await showOrderStatusHistory(detailPath, row);
        showInvoices(related);
        if (current !== row) return;
        const target = el('order-tags');
        target.replaceChildren();
        const tags = await request(detailPath + '/tags');
        if (current !== row) return;
        target.replaceChildren(...tags.map(tag => {
            const item = document.createElement('li');
            item.textContent = tag.label;
            return item;
        }));
        const select = el('customer-select').elements.customer;
        if (select.value !== String(row.customer_id)) {
            select.value = row.customer_id;
            await showCustomer(row.customer_id);
        }
        await showInvoiceLines(detailPath, row);
        if (current !== row) return;
        await showOrderPayments(detailPath, row);
        if (current?.id !== row.id) return;
        if (current !== row) return;
        await showOrderNoteEntry(detailPath, row);
        await showTasks(detailPath, row);
        if (current?.id !== row.id) return;
        await showCustomerCard(row);
        if (current !== row) return;
        await showOrderHolds(detailPath, row);
    }
    else {
        await showReturnableLines(detailPath, row);
        if (current?.id !== row.id) return;
        await showInventoryLots(row);
        if (current?.id !== row.id) return;
        if (current !== row) return;
        await showDueChanges(detailPath, row);
        const assignment = el('assign');
        const owners = [{id: '', name: '未割当'}, ...master.staff];
        if (row.owner_id != null && !master.staff.some(staff => staff.id === row.owner_id)) {
            owners.push({id: row.owner_id, name: (row.owner ?? '不明') + '（現在の担当）'});
        }
        options(assignment, 'owner', owners);
        assignment.elements.owner.value = row.owner_id ?? '';
        assignment.elements.status.value = row.status;
        if (current !== row) return;
        await showJobOwnerHistory(detailPath, row);
        const form = el('deliver');
        const eligible = items.filter(item => item.order_status !== 'cancelled');
        const hasCancelled = eligible.length !== items.length;
        el('delivery-registration').hidden = hasCancelled && !eligible.length;
        el('cancelled-order-notice').hidden = !hasCancelled;
        options(form, 'line', eligible, 'label');
        const line = form.elements.line;
        line.onchange = () => options(form, 'site',
            related.filter(site => site.line_id === Number(line.value)), 'label');
        line.onchange();
        const history = el('cancelled-order-history');
        history.hidden = true;
        if (hasCancelled) {
            const deliveries = await request(detailPath + '/cancelled-order-deliveries');
            if (current?.id !== row.id) return;
            const target = el('cancelled-order-deliveries');
            if (deliveries.length) {
                table(target, ['明細', '納品日', '追跡番号', '納品数', '状態'], deliveries.map(delivery =>
                    [delivery.label, delivery.shipped_on, delivery.tracking, delivery.quantity,
                        delivery.voided_at ? '出荷取消済み' : '登録済み']));
            } else {
                target.textContent = '納品履歴はありません';
            }
            history.hidden = false;
        }
        if (current !== row) return;
        await showQualityFindings(detailPath, row);
        await showFailedCheckFindings(detailPath, row);
        await showQualityRuns(detailPath, row);
        if (current?.id !== row.id) return;
        await showStepMachines(detailPath, row);
        await showOutsourcing(detailPath, row);
        if (current === row) await showStepRuns(detailPath, row);
        if (current?.id === row.id) await showShipmentCancellations(detailPath, row);
        if (current !== row) return;
        await showShipmentReceipts(detailPath, row);
    }
    if (current?.id === row.id) await showArtworkVersions(detailPath, row);
    if (current?.id === row.id) await showRevisionQuantities(detailPath, row);
}

async function showRevisionQuantities(detailPath, row) {
    const target = el('revision-quantities');
    target.replaceChildren();
    const lines = await request(detailPath + '/revision-quantities');
    if (current?.id !== row.id) return;
    if (!lines.length) {
        target.textContent = '明細はありません';
        return;
    }
    const withVersion = (quantity, version) => quantity == null ? null : quantity + '（第' + version + '版）';
    table(target, ['明細', '初版', '承認済み', '未承認'], lines.map(line =>
        [line.label, line.initial_quantity, withVersion(line.approved_quantity, line.approved_version),
         withVersion(line.unapproved_quantity, line.unapproved_version)]));
}

async function showArtworkVersions(detailPath, row) {
    const target = el('artwork-versions');
    target.replaceChildren();
    const files = await request(detailPath + '/artwork-versions');
    if (current?.id !== row.id) return;
    if (!files.length) {
        target.textContent = '入稿ファイルはありません';
        return;
    }
    table(target, ['明細', '版', 'ファイル名', '入稿日'], files.map(file =>
        [file.label, file.version_label, file.filename, file.submitted_at]));
}

async function showOrderNoteEntry(detailPath, row) {
    const form = el('add-order-note');
    const target = el('recorded-order-notes');
    form.querySelector('button').disabled = true;
    target.replaceChildren();
    const {staff, notes} = await request(detailPath + '/note-entry');
    if (current !== row) return;
    options(form, 'staff', staff);
    if (staff.some(person => person.id === row.owner_id)) form.elements.staff.value = row.owner_id;
    form.querySelector('button').disabled = !staff.length;
    table(target, ['記録日時', '担当者', 'メモ'], notes.map(note => [note.recorded_on, note.staff, note.body]));
}

async function showCustomer(id) {
    const customer = await request('/api/sales/customers/' + id);
    if (el('customer-select').elements.customer.value !== String(customer.id)) return;
    el('customer-info').textContent = '取引先コード: ' + customer.code + '　取引先名: ' + customer.name;
    if (customer.contacts.length) {
        table(el('customer-contacts'), ['担当者', 'メールアドレス', '役割'], customer.contacts.map(contact =>
            [contact.name, contact.email, contact.role]));
    } else {
        el('customer-contacts').textContent = '連絡先は登録されていません';
    }
}

function showSitePlans(plans) {
    const target = el('site-plans');
    if (!plans.length) {
        target.textContent = '納品先別の予定はありません';
        return;
    }
    table(target, ['明細', '納品先', '予定数', '納品済', '残数'], plans.map(plan =>
        [plan.label, plan.site, plan.planned, plan.delivered,
         plan.planned == null ? null : plan.planned - plan.delivered]));
}

async function showTasks(detailPath, order) {
    const target = el('tasks');
    target.replaceChildren();
    const tasks = await request(detailPath + '/tasks');
    if (current?.id !== order.id) return;
    if (!tasks.length) {
        target.textContent = '残っている確認タスクはありません';
        return;
    }
    table(target, ['確認内容', '担当', '期限', '完了日'], tasks.map(task => {
        const form = document.createElement('form');
        const date = document.createElement('input');
        date.type = 'date';
        date.required = true;
        date.value = new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Tokyo'});
        date.setAttribute('aria-label', task.title + 'の完了日');
        const submit = document.createElement('button');
        submit.textContent = '完了にする';
        form.append(date, submit);
        form.onsubmit = run(async () => {
            submit.disabled = true;
            try {
                await request(detailPath + '/tasks/complete', {task: task.id, closed_on: date.value});
                el('message').textContent = '完了日を登録しました';
                await refresh();
            } catch (error) {
                submit.disabled = false;
                throw error;
            }
        });
        return [task.title, task.staff, task.due_on, form];
    }));
}

async function showArtworkReviews(detailPath, row) {
    const form = el('add-artwork-review');
    const target = el('artwork-reviews');
    form.querySelector('button').disabled = true;
    target.replaceChildren();
    const {files, reviews, staff} = await request(detailPath + '/artwork-reviews');
    if (current !== row) return;
    const titles = new Map(files.map(file => [file.id, file.label + ' ' + file.version_label + '版 ' + file.filename]));
    const latest = files.filter(file => file.latest);
    options(form, 'file', latest.map(file => ({id: file.id, name: titles.get(file.id)})));
    options(form, 'staff', staff);
    form.querySelector('button').disabled = !latest.length || !staff.length;
    const decisions = {approved: '承認', returned: '差し戻し'};
    table(target, ['入稿ファイル', '審査担当', '結果', '備考', '審査日時'], reviews.map(review =>
        [titles.get(review.file_id), review.reviewer, decisions[review.decision] ?? review.decision,
         review.note, review.checked_on]));
}

async function showCustomerCard(order) {
    const target = el('customer-card');
    target.replaceChildren();
    const customer = await request('/api/sales/customers/' + order.customer_id + '/terms');
    if (current?.id !== order.id) return;
    const name = document.createElement('p');
    name.textContent = customer.name + '（' + customer.code + '）';
    target.append(name);
    if (!customer.terms.length) {
        target.append('請求の取り決めは登録されていません');
        return;
    }
    const terms = document.createElement('div');
    table(terms, ['請求締め日', '支払いまでの日数', '税区分'], customer.terms.map(term =>
        [term.billing_closing_day?.trim() || '未登録',
            term.payment_days == null ? null : term.payment_days + '日', term.tax_mode]));
    target.append(terms);
}

async function showArtworkFileForm(detailPath, row, items) {
    const form = el('add-artwork-file');
    options(form, 'line', items, 'label');
    form.querySelector('button').disabled = !items.length;
}

function showInvoices(invoices) {
    const target = el('invoices');
    if (!invoices.length) {
        target.textContent = '請求はありません';
        return;
    }
    const yen = value => value.toLocaleString('ja-JP') + '円';
    table(target, ['請求番号', '請求日', '請求額', '入金額', '未入金額'], invoices.map(invoice =>
        [invoice.number, invoice.issued_on, yen(invoice.billed), yen(invoice.paid), yen(invoice.outstanding)]));
}

function showReturns(returns) {
    const target = el('returns');
    if (!returns.length) {
        target.textContent = '返品履歴はありません';
        return;
    }
    table(target, ['返品番号', '作業指示', '出荷日', '納品先', '追跡番号', '明細', '返品数', '返品理由'],
        returns.map(record => [record.id, record.job_number, record.shipped_on, record.site,
            record.tracking, record.label, record.quantity, record.reason]));
}

async function showInvoiceLines(detailPath, order) {
    const target = el('invoice-lines');
    target.replaceChildren();
    const lines = await request(detailPath + '/invoice-lines');
    if (current?.id !== order.id) return;
    if (!lines.length) {
        target.textContent = '請求明細はありません';
        return;
    }
    const yen = value => value == null ? null : value.toLocaleString('ja-JP') + '円';
    table(target, ['請求番号', '明細', '数量', '明細金額'], lines.map(line =>
        [line.number, line.label, line.quantity, yen(line.amount)]));
}

async function showDestinationSplits(detailPath, order, items) {
    const form = el('destination-split');
    const button = form.querySelector('button');
    const plans = el('destination-plans');
    plans.hidden = order.status !== 'confirmed';
    if (plans.hidden) return;
    button.disabled = true;
    const sites = await request(detailPath + '/destination-splits');
    if (current?.id !== order.id) return;
    options(form, 'line', items, 'label');
    const line = form.elements.line;
    const site = form.elements.site;
    const quantity = form.elements.quantity;
    site.onchange = () => {
        const plan = sites.find(item => item.line_id === Number(line.value) && item.id === Number(site.value));
        quantity.value = plan?.quantity ?? 0;
    };
    line.onchange = () => {
        const choices = sites.filter(item => item.line_id === Number(line.value));
        const distinct = [...new Map(choices.map(item => [item.id, item])).values()];
        options(form, 'site', distinct, 'label');
        site.onchange();
        button.disabled = !distinct.length;
    };
    line.onchange();
}

async function showDueChangeForm(detailPath, row) {
    el('due-change-form').hidden = row.status !== 'confirmed';
    el('request-due-change').elements.due_on.value = row.due_on ?? '';
}

function run(action) {
    return async event => {
        event?.preventDefault();
        el('message').textContent = '';
        try { await action(event); }
        catch (error) { el('message').textContent = error.message; }
    };
}

async function refresh() {
    const overdueOnly = !sales && el('overdue-outsourcing').checked;
    const unassignedOnly = !sales && el('unassigned-only').checked;
    const includeCancelled = !sales && el('include-cancelled-orders').checked;
    const filters = new URLSearchParams();
    if (overdueOnly) filters.set('outsourcing', 'overdue');
    if (unassignedOnly) filters.set('owner', 'none');
    if (includeCancelled) filters.set('cancelled', 'include');
    const rows = await request(filters.size ? endpoint + '?' + filters : endpoint);
    if (!sales && (el('overdue-outsourcing').checked !== overdueOnly ||
        el('unassigned-only').checked !== unassignedOnly ||
        el('include-cancelled-orders').checked !== includeCancelled)) return;
    if (!sales && el('job-sort').value === 'due') {
        rows.sort((left, right) => {
            if (!left.due_on || !right.due_on) return Number(!left.due_on) - Number(!right.due_on);
            return left.due_on.localeCompare(right.due_on);
        });
    }
    const yen = value => value == null ? null : value.toLocaleString('ja-JP') + '円';
    table(el('list'), ['番号','件名',sales ? '取引先' : '担当','状態','納期',...(sales ? ['見込金額'] : []),'詳細'], rows.map(row => {
        const button = document.createElement('button');
        button.textContent = '開く';
        button.onclick = run(() => show(row));
        const status = states[row.status] ?? row.status;
        return [row.number, row.title, sales ? row.customer : row.owner,
            row.due_change_pending ? status + '・納期変更確認待ち' : status, row.due_on,
            ...(sales ? [yen(row.expected_amount)] : []), button];
    }));
    if (current) {
        const updated = rows.find(row => row.id === current.id);
        if (updated) await show(updated);
        else if (!sales) {
            current = undefined;
            el('detail').hidden = true;
        }
    }
    return rows;
}

// Opens the job given as ?job=<id>, e.g. when coming from a sales order line.
async function showOrderStatusHistory(detailPath, row) {
    const target = el('order-status-history');
    target.replaceChildren();
    const history = await request(detailPath + '/status-history');
    if (current !== row) return;
    if (!history.length) {
        target.textContent = '受注状態の履歴はありません';
        return;
    }
    table(target, ['日時（UTC）', '状態'], history.map(event =>
        [event.created_at, states[event.state] ?? event.state]));
}

async function openLinkedJob(rows) {
    const id = new URLSearchParams(location.search).get('job');
    if (id === null) return;
    const matchesId = row => String(row.id) === id;
    let job = rows?.find(matchesId);
    if (!job) {
        const jobs = await request(endpoint + '?cancelled=include');
        job = jobs.find(matchesId);
        if (!job) throw new Error('指定された作業指示が見つかりません');

        el('include-cancelled-orders').checked = true;
        await refresh();
    }
    await show(job);
    el('detail').scrollIntoView();
}

let urgentNoteSearch = 0;
async function searchUrgentNotes() {
    const {q} = Object.fromEntries(new FormData(el('urgent-note-search')));
    const target = el('urgent-note-list');
    const searchId = ++urgentNoteSearch;
    target.replaceChildren();
    const notes = await request('/api/sales/urgent-notes?' + new URLSearchParams({q}));
    if (searchId !== urgentNoteSearch) return;
    if (!notes.length) {
        target.textContent = '該当する記録はありません';
        return;
    }
    table(target, ['受注番号', '件名', '取引先', '記録日', '記録者', '内容'], notes.map(note =>
        [note.number, note.title, note.customer, note.recorded_on, note.author, note.body]));
}

async function showOrderHolds(detailPath, row) {
    const target = el('order-holds');
    target.replaceChildren();
    const holds = await request(detailPath + '/holds');
    if (current !== row) return;
    if (!holds.length) {
        target.textContent = '保留の記録はありません';
        return;
    }
    table(target, ['理由', '保留日', '解除日', '操作'], holds.map(hold => {
        let action = '解除済み';
        if (!hold.released_on) {
            action = document.createElement('button');
            action.textContent = '解除';
            action.onclick = run(async () => {
                action.disabled = true;
                try {
                    const saved = await request(detailPath + '/holds/release', {hold: hold.id});
                    el('message').textContent = saved.released_on + ' の日付で保留を解除しました';
                    await refresh();
                } catch (error) {
                    action.disabled = false;
                    throw error;
                }
            });
        }
        return [hold.reason, hold.opened_on, hold.released_on || '—', action];
    }));
}

async function refreshDraftQuotes() {
    const quotes = await request('/api/sales/draft-quotes');
    const yen = value => value == null ? null : value.toLocaleString('ja-JP') + '円';
    el('quote-detail').hidden = true;
    if (!quotes.length) {
        el('quote-list').textContent = '下書き見積はありません';
        return;
    }
    table(el('quote-list'), ['見積番号', '件名', '取引先', '有効期限', '見積合計', '明細'], quotes.map(quote => {
        const button = document.createElement('button');
        button.textContent = '開く';
        button.onclick = () => {
            el('quote-title').textContent = quote.number + ' ' + quote.title;
            if (quote.lines.length) {
                table(el('quote-lines'), ['商品', '数量', '単価', '小計'], quote.lines.map(line =>
                    [line.product, line.quantity, yen(line.unit_price), yen(line.amount)]));
            } else {
                el('quote-lines').textContent = '明細はありません';
            }
            const extend = el('extend-quote');
            extend.reset();
            extend.elements.expires_on.min = quote.expires_on ?? '';
            extend.onsubmit = run(async () => {
                const {expires_on} = Object.fromEntries(new FormData(extend));
                const result = await request('/api/sales/quotes/' + quote.id + '/extend', {expires_on});
                await refreshDraftQuotes();
                el('message').textContent = result.number + ' の有効期限を ' + result.expires_on + ' に延長しました';
            });
            el('quote-detail').hidden = false;
        };
        return [quote.number, quote.title, quote.customer, quote.expires_on, yen(quote.total), button];
    }));
}

async function refreshAcceptedQuotes() {
    const quotes = await request('/api/sales/accepted-quotes');
    if (!quotes.length) {
        el('accepted-quote-list').textContent = '採用済み見積はありません';
        return;
    }
    table(el('accepted-quote-list'), ['見積番号', '見積件名', '取引先', '受注番号', '受注件名', '受注'], quotes.map(quote => {
        const button = document.createElement('button');
        button.textContent = '受注を開く';
        button.onclick = run(() => show(quote));
        return [quote.quote_number, quote.quote_title, quote.customer, quote.number, quote.title, button];
    }));
}

async function showOrderPayments(detailPath, row) {
    const form = el('add-payment');
    const target = el('payment-history');
    form.querySelector('button').disabled = true;
    target.replaceChildren();
    const {invoices, payments} = await request(detailPath + '/payments');
    if (current !== row) return;
    const eligible = invoices.filter(invoice => !['draft', 'cancelled', 'voided'].includes(invoice.status));
    options(form, 'invoice', eligible, 'number');
    form.querySelector('button').disabled = !eligible.length;
    table(target, ['請求番号', '入金日', '入金額'], payments.map(payment =>
        [payment.number, payment.paid_on, payment.amount.toLocaleString('ja-JP') + '円']));
}

function bind(form, action, successMessage = '登録しました') {
    form.onsubmit = run(async () => {
        const data = Object.fromEntries(new FormData(form));
        await action(data);
        el('message').textContent = successMessage;
        await refresh();
    });
}

function bindOrderQuantity(input) {
    const target = el('quantity-error');
    const message = '数量は1以上の整数で入力してください';

    input.addEventListener('input', () => {
        const value = input.value;
        const invalid = value && (!/^\d+$/.test(value) || BigInt(value) > 9223372036854775807n);
        input.setCustomValidity(invalid ? message : '');
        input.removeAttribute('aria-invalid');
        target.textContent = '';
    });
    input.addEventListener('invalid', event => {
        event.preventDefault();
        input.setAttribute('aria-invalid', 'true');
        target.textContent = input.validity.valueMissing && !input.validity.badInput
            ? '数量を入力してください' : message;
        input.focus();
    });
}

function bindDelivery(form) {
    const submit = form.querySelector('button');
    let attempt;
    bind(form, async data => {
        const payload = {...data, job: current.id};
        const fingerprint = JSON.stringify(payload);
        if (attempt?.fingerprint !== fingerprint) {
            attempt = {fingerprint, key: crypto.randomUUID()};
        }

        submit.disabled = true;
        try {
            await request('/api/production/deliveries', {...payload, request_key: attempt.key});
            attempt = undefined;
            form.elements.quantity.value = '';
        } finally {
            submit.disabled = false;
        }
    });
}

function bindStaffShifts(form) {
    const owner = form.elements.owner;
    const heading = document.createElement('h4');
    heading.textContent = '選択中の担当者の勤務予定';
    const target = document.createElement('div');
    target.id = 'staff-shifts';
    target.setAttribute('aria-live', 'polite');
    form.after(heading, target);

    const refreshShifts = run(async () => {
        const staffId = owner.value;
        if (!staffId) {
            target.textContent = '担当者を選択してください';
            return;
        }
        target.textContent = '勤務予定を読み込み中';
        try {
            const shifts = await request('/api/production/staff/' + staffId + '/shifts');
            if (owner.value !== staffId) return;
            if (shifts.length) {
                table(target, ['勤務日', '開始時刻', '終了時刻'], shifts.map(shift =>
                    [shift.work_on, shift.starts_at, shift.ends_at]));
            } else {
                target.textContent = '勤務予定は登録されていません';
            }
        } catch (error) {
            if (owner.value !== staffId) return;
            target.textContent = '勤務予定を取得できませんでした';
            throw error;
        }
    });
    owner.addEventListener('change', refreshShifts);
    refreshShifts();
}

run(async () => {
    master = await request('/api/master');
    el('refresh').onclick = run(async () => {
        await refresh();
        if (sales) {
            await refreshDraftQuotes();
            await refreshAcceptedQuotes();
        }
    });
    const artworkHeading = document.createElement('h3');
    artworkHeading.textContent = '入稿ファイル（版）';
    const artworkVersions = document.createElement('div');
    artworkVersions.id = 'artwork-versions';
    el('lines').after(artworkHeading, artworkVersions);
    const revisionHeading = document.createElement('h3');
    revisionHeading.textContent = '数量の比較（初版・承認済み・未承認）';
    const revisionQuantities = document.createElement('div');
    revisionQuantities.id = 'revision-quantities';
    el('lines').after(revisionHeading, revisionQuantities);
    if (sales) {
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>入稿ファイルの登録</h3>
            <form id="add-artwork-file"><label>受注明細<select name="line" required></select></label><label>ファイル名<input name="filename" type="text" required></label><label>版<input name="version_label" type="text" required></label><button>登録</button></form>
        `);
        const addArtworkFile = el('add-artwork-file');
        bind(addArtworkFile, async data => {
            await request(endpoint + '/' + current.id + '/artwork-files', data);
            addArtworkFile.reset();
        });
        options(el('create'), 'customer', master.customers);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>取引先の連絡先</h3>
            <form id="customer-contact"><label>連絡先名<input name="name" type="text" required></label><label>メールアドレス<input name="email" type="email" required></label><label>役割<input name="role" type="text" required></label><button>登録</button></form>
            <div id="customer-contacts"></div>
        `);
        const contact = el('customer-contact');
        bind(contact, async data => {
            await request('/api/sales/customers/' + current.customer_id + '/contacts', data);
            contact.reset();
        });
        const create = el('create');
        options(create, 'product', master.products);
        if (!master.products.length) {
            create.elements.product.add(new Option('取り扱い中の商品がありません', ''));
            create.querySelector('button').disabled = true;
        }
        options(el('customer-select'), 'customer', master.customers);
        const customerSelect = el('customer-select').elements.customer;
        customerSelect.onchange = run(() => showCustomer(customerSelect.value));
        el('customer-select').onsubmit = event => event.preventDefault();
        await showCustomer(customerSelect.value);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>着手後の納期変更</h3>
            <div id="due-change-form">            <form id="request-due-change"><label>変更後の納期<input name="due_on" type="date" required></label><button>制作へ連絡</button></form></div>
        `);
        const requestDueChange = el('request-due-change');
        bind(requestDueChange, async data => {
            await request(endpoint + '/' + current.id + '/due-change', data);
            requestDueChange.reset();
        });
        el('confirm').insertAdjacentHTML('afterend', `
            <div id="destination-plans" hidden><h3>納品先ごとの予定数</h3>
            <form id="destination-split">
            <label>対象明細<select name="line" required></select></label>
            <label>納品先<select name="site" required></select></label>
            <label>予定数<input type="number" name="quantity" min="0" required></label>
            <button>保存</button></form></div>
        `);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>入稿の審査</h3>
            <form id="add-artwork-review"><label>最新版<select name="file" required></select></label><label>審査担当<select name="staff" required></select></label><label>結果<select name="decision"><option value="approved">承認</option><option value="returned">差し戻し</option></select></label><label>備考<input name="note"></label><button>登録</button></form>
            <div id="artwork-reviews"></div>
        `);
        const addArtworkReview = el('add-artwork-review');
        bind(addArtworkReview, async data => {
            await request(endpoint + '/' + current.id + '/artwork-reviews', data);
            addArtworkReview.reset();
        });
        bind(el('destination-split'), data => request(endpoint + '/' + current.id + '/destination-splits', data));
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>分割入金</h3>
            <form id="add-payment"><label>請求番号<select name="invoice" required></select></label><label>入金日<input name="paid_on" type="date" required></label><label>入金額（円）<input name="amount" type="number" required min="1" step="1"></label><button>登録</button></form>
            <div id="payment-history"></div>
        `);
        const payment = el('add-payment');
        bind(payment, async data => {
            const button = payment.querySelector('button');
            button.disabled = true;
            try {
                await request(endpoint + '/' + current.id + '/payments', data);
                payment.reset();
            } finally {
                button.disabled = false;
            }
        });
        const invoiceHeading = document.createElement('h3');
        invoiceHeading.textContent = '請求・入金';
        const invoices = document.createElement('div');
        invoices.id = 'invoices';
        const invoiceLineHeading = document.createElement('h4');
        invoiceLineHeading.textContent = '請求明細';
        const invoiceLines = document.createElement('div');
        invoiceLines.id = 'invoice-lines';
        el('confirm').after(invoiceHeading, invoices, invoiceLineHeading, invoiceLines);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>受注の状態履歴</h3>
            <div id="order-status-history"></div>
        `);
        const taskHeading = document.createElement('h3');
        taskHeading.textContent = '残っている確認タスク';
        const tasks = document.createElement('div');
        tasks.id = 'tasks';
        el('lines').after(taskHeading, tasks);
        const customerCardHeading = document.createElement('h3');
        customerCardHeading.textContent = '顧客カード';
        const customerCard = document.createElement('div');
        customerCard.id = 'customer-card';
        el('lines').before(customerCardHeading, customerCard);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>担当者付きメモ</h3>
            <form id="add-order-note"><label>担当者<select name="staff" required></select></label><label>メモ<textarea name="body" required></textarea></label><button>登録</button></form>
            <div id="recorded-order-notes"></div>
        `);
        const addOrderNote = el('add-order-note');
        bind(addOrderNote, async data => {
            await request(endpoint + '/' + current.id + '/notes', data);
            addOrderNote.reset();
        });
        bindOrderQuantity(el('create').elements.quantity);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>保留と解除履歴</h3>
            <div id="order-holds"></div>
        `);
        bind(el('create'), data => request(endpoint, data));
        bind(el('payment-days'), data => request(endpoint + '/' + current.id, data), '更新しました');
        const addTag = el('add-order-tag');
        bind(addTag, async data => {
            await request(endpoint + '/' + current.id + '/tags', data);
            addTag.reset();
        });
        el('urgent-note-search').onsubmit = run(searchUrgentNotes);
        el('confirm').onclick = run(async () => {
            await request(endpoint + '/' + current.id + '/confirm', {});
            await refresh();
        });
        await refreshAcceptedQuotes();
    } else {
        const machineHeading = document.createElement('h3');
        machineHeading.textContent = '工程の作業順と設備';
        const machines = document.createElement('div');
        machines.id = 'step-machines';
        el('lines').after(machineHeading, machines);
        const outsourcingHeading = document.createElement('h3');
        outsourcingHeading.textContent = '外注先と戻り予定日';
        const outsourcing = document.createElement('div');
        outsourcing.id = 'outsourcing';
        machines.after(outsourcingHeading, outsourcing);
        el('assign').insertAdjacentHTML('beforebegin', `
            <h3>返品登録</h3>
            <form id="return-shipment"><label>出荷明細<select name="shipment_line" required></select></label>
            <label>返品数<input name="quantity" type="number" min="1" required></label>
            <label>返品理由<input name="reason" required></label><button>登録</button></form>
            <p id="return-status" hidden>返品を登録できる出荷明細がありません。</p>
            <h3>返品履歴</h3><div id="returns"></div>
        `);
        const returnForm = el('return-shipment');
        bind(returnForm, async data => {
            const button = returnForm.querySelector('button');
            button.disabled = true;
            try {
                await request(endpoint + '/' + current.id + '/returns', data);
                returnForm.reset();
            } catch (error) {
                button.disabled = false;
                throw error;
            }
        });
        el('assign').insertAdjacentHTML('beforebegin', `
            <h3>検品登録</h3>
            <form id="quality-check"><label>工程実績<select name="run" required></select></label><label>検品数<input name="inspected" type="number" min="1" required></label><label>不良数<input name="rejected" type="number" min="0" required></label><label>結果<select name="outcome" required><option value="passed">合格</option><option value="failed">不合格</option></select></label><button>登録</button></form>
            <p id="quality-check-status" hidden>検品を登録できる工程実績がありません。</p>
        `);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>検品指摘と対応</h3>
            <form id="append-quality-resolution"><label>指摘<select name="finding" required></select></label><label>対応内容<textarea name="resolution" required></textarea></label><button>追記</button></form>
            <div id="quality-findings"></div>
            <h4>不合格実績と指摘</h4>
            <div id="failed-check-findings"></div>
        `);
        const appendQualityResolution = el('append-quality-resolution');
        bind(appendQualityResolution, async data => {
            await request(endpoint + '/' + current.id + '/quality-findings/resolution', data);
            appendQualityResolution.reset();
        });
        const quality = el('quality-check');
        bind(quality, async data => {
            await request(endpoint + '/' + current.id + '/quality-checks', data);
            quality.reset();
        });
        const assign = el('assign');
        assign.elements.owner.required = false;
        assign.querySelector('button').insertAdjacentHTML('beforebegin',
            '<label>作業状態<select name="status" required><option value="queued">着手待ち</option>' +
            '<option value="in_progress">作業中</option><option value="done">完了</option></select></label>');
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>担当者の変更履歴</h3>
            <div id="job-owner-history"></div>
        `);
        bind(el('assign'), data => request(endpoint + '/' + current.id + '/assign', data));
        bindStaffShifts(el('assign'));
        const reserve = el('reserve-material');
        bind(reserve, async data => {
            await request(endpoint + '/' + current.id + '/material-allocations', data);
            reserve.reset();
        });
        bindDelivery(el('deliver'));
        options(el('shift'), 'staff', master.staff);
        bind(el('shift'), data => request('/api/production/shifts', data));
        el('deliver').insertAdjacentHTML('afterend', '<h3>出荷取消</h3><div id="shipment-cancellations"></div>');
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>納期変更の確認待ち</h3>
            <div id="job-due-changes"></div>
        `);
        el('overdue-outsourcing').onchange = run(refresh);
        const dutyFilter = el('duty-filter');
        dutyFilter.elements.on.value = new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Tokyo'});
        dutyFilter.onsubmit = run(showStaffOnDuty);
        await showStaffOnDuty();
        el('unassigned-only').onchange = run(refresh);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>出荷の受領</h3>
            <form id="shipment-receipt"><label>出荷<select name="shipment" required></select></label><label>受領状態<select name="status"><option value="not_received">未受領</option><option value="partial">一部受領</option><option value="received">受領済み</option></select></label><label>受領日<input name="received_on" type="date"></label><button>保存</button></form>
            <div id="shipment-receipts"></div>
        `);
        const shipmentReceipt = el('shipment-receipt');
        bind(shipmentReceipt, async data => {
            await request(endpoint + '/' + current.id + '/receipts', data);
            shipmentReceipt.reset();
        });
        el('include-cancelled-orders').onchange = run(refresh);
        el('job-sort').onchange = run(refresh);
        el('detail').insertAdjacentHTML('beforeend', `
            <h3>工程実績</h3>
            <form id="add-step-run"><label>工程<select name="step" required></select></label><label>記録担当<select name="staff" required></select></label><label>開始日時<input name="started_on" type="datetime-local" required></label><label>終了日時<input name="ended_on" type="datetime-local" required></label><label>良品数<input name="good_count" type="number" required min="0" step="1"></label><button>登録</button></form>
            <div id="step-runs"></div>
        `);
        const form = el('add-step-run');
        bind(form, async data => {
            await request(endpoint + '/' + current.id + '/step-runs', data);
            form.reset();
        });
        const machineFilter = el('machine-filter');
        options(machineFilter, 'machine', master.machines.map(machine =>
            ({...machine, name: machine.location ? machine.name + '（' + machine.location + '）' : machine.name})));
        machineFilter.elements.on.value = new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Tokyo'});
        machineFilter.onsubmit = run(showMachineSteps);
        if (master.machines.length) await showMachineSteps();
    }
    const sitePlanHeading = document.createElement('h3');
    sitePlanHeading.textContent = '納品先別の予定数';
    const sitePlans = document.createElement('div');
    sitePlans.id = 'site-plans';
    el('lines').after(sitePlanHeading, sitePlans);
    const rows = await refresh();
    if (sales) await refreshDraftQuotes();
    else await openLinkedJob(rows);
})();