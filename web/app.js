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

const states = {draft:'下書き',confirmed:'確定',cancelled:'取消',queued:'着手待ち',in_progress:'作業中',done:'完了'};

async function show(row) {
    const detailPath = endpoint + '/' + row.id;
    const [items, sites] = await Promise.all([
        request(detailPath),
        sales ? [] : request(detailPath + '/sites')
    ]);
    current = row;
    el('detail').hidden = false;
    el('title').textContent = row.number + ' ' + row.title;
    table(el('lines'), ['明細', sales ? '確定数' : '割当数', '納品済', '残数'], items.map(item =>
        [item.label, item.quantity, item.delivered, item.quantity - item.delivered]));
    if (sales) el('confirm').disabled = row.status !== 'draft';
    else {
        const form = el('deliver');
        options(form, 'line', items, 'label');
        const line = form.elements.line;
        line.onchange = () => options(form, 'site',
            sites.filter(site => site.line_id === Number(line.value)), 'label');
        line.onchange();
    }
    if (!sales) await showGoodCountRuns(detailPath, row);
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
    const rows = await request(endpoint);
    table(el('list'), ['番号','件名',sales ? '取引先' : '担当','状態','納期','詳細'], rows.map(row => {
        const button = document.createElement('button');
        button.textContent = '開く';
        button.onclick = run(() => show(row));
        return [row.number, row.title, sales ? row.customer : row.owner, states[row.status], row.due_on, button];
    }));
    if (current) {
        const updated = rows.find(row => row.id === current.id);
        if (updated) await show(updated);
    }
}

function bind(form, action) {
    form.onsubmit = run(async () => {
        const data = Object.fromEntries(new FormData(form));
        await action(data);
        el('message').textContent = '登録しました';
        await refresh();
    });
}

async function showGoodCountRuns(detailPath, job) {
    const target = el('good-count-runs');
    target.replaceChildren();
    const runs = await request(detailPath + '/good-count-runs');
    if (current?.id !== job.id) return;
    if (!runs.length) {
        target.textContent = '集計に採用した実績はありません';
        return;
    }
    const byStep = new Map();
    for (const run of runs) {
        if (!byStep.has(run.step_id)) byStep.set(run.step_id, []);
        byStep.get(run.step_id).push(run);
    }
    for (const stepRuns of byStep.values()) {
        const {process, sequence} = stepRuns[0];
        const sum = stepRuns.reduce((total, run) => total + run.good_count, 0);
        const heading = document.createElement('h4');
        const name = process ?? '工程名なし';
        heading.textContent = (sequence == null ? name : sequence + ' ' + name) + '（良品数合計 ' + sum + '）';
        const lines = document.createElement('div');
        table(lines, ['実績番号', '開始', '終了', '良品数'], stepRuns.map(run =>
            [run.id, run.started_on, run.ended_on, run.good_count]));
        target.append(heading, lines);
    }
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

run(async () => {
    master = await request('/api/master');
    el('refresh').onclick = run(refresh);
    if (sales) {
        options(el('create'), 'customer', master.customers);
        options(el('create'), 'product', master.products);
        bind(el('create'), data => request(endpoint, data));
        el('confirm').onclick = run(async () => {
            await request(endpoint + '/' + current.id + '/confirm', {});
            await refresh();
        });
    } else {
        options(el('assign'), 'owner', master.staff);
        bind(el('assign'), data => request(endpoint + '/' + current.id + '/assign', data));
        bindDelivery(el('deliver'));
        const runsHeading = document.createElement('h3');
        runsHeading.textContent = '良品数の集計に採用した実績';
        const runs = document.createElement('div');
        runs.id = 'good-count-runs';
        el('deliver').after(runsHeading, runs);
    }
    await refresh();
})();