'use strict';

const element = id => document.getElementById(id);
const text = (id, value) => { element(id).textContent = value; };
const number = new Intl.NumberFormat();
const count = value => Number.isFinite(value) ? number.format(value) : '—';
const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
const buttons = document.querySelectorAll('[data-direction]');
const datumFields = document.querySelectorAll('[data-datum]');
let direction = 'inbound';
let latest = null;
let loading = false;
let walletLoading = false;
let actionPending = false;

function bytes(value) {
  if (!Number.isFinite(value) || value < 0) return '—';
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value)} ${units[unit]}`;
}

function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '—';
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;
}

function status(id, label, state) {
  text(id, label);
  element(id).dataset.state = state;
}

function renderPeers() {
  const rows = element('peer-rows');
  const peers = (latest?.node?.peers ?? [])
    .filter(peer => Boolean(peer.inbound) === (direction === 'inbound'))
    .sort((a, b) => Number(Boolean(b.xbtverified)) - Number(Boolean(a.xbtverified))
      || (a.conntime ?? 0) - (b.conntime ?? 0));
  if (!peers.length) {
    const row = document.createElement('tr');
    const cell = row.insertCell();
    cell.colSpan = 6;
    cell.textContent = latest?.node ? `No ${direction} peers connected` : 'Peer data unavailable';
    rows.replaceChildren(row);
    return;
  }
  rows.replaceChildren(...peers.map(peer => {
    const row = document.createElement('tr');
    const proof = peer.inbound ? (peer.xbtverified ? 'Verified' : 'Pending') : '—';
    const fields = [
      peer.addr, peer.subver, peer.v2_connection ? 'v2' : 'v1', proof,
      peer.pingtime > 0 ? `${Math.round(peer.pingtime * 1000)} ms` : '—',
      duration(latest.sampled_at - peer.conntime),
    ];
    for (const value of fields) row.insertCell().textContent = value || '—';
    if (peer.xbtverified) row.cells[3].dataset.proof = 'verified';
    if (latest?.simulation) {
      row.dataset.peerId = peer.id;
      row.tabIndex = 0;
    }
    return row;
  }));
}

function render(snapshot) {
  const connected = !latest?.node && snapshot.node;
  latest = snapshot;
  const { node, datum } = snapshot;
  const peers = node?.peers ?? [];
  const inbound = peers.filter(peer => peer.inbound);
  const outbound = peers.filter(peer => !peer.inbound);
  const chain = node?.chain;
  status('connection', node ? 'Node connected' : 'Node unavailable', node ? 'ok' : 'error');
  renderControls(snapshot);
  text('network', `Bitcoin BLAKE2b · ${snapshot.network}`);
  text('updated', `Updated ${new Date(snapshot.sampled_at * 1000).toLocaleTimeString()}`);
  text('height', count(chain?.blocks));
  text('sync', chain ? (chain.initialblockdownload ? `${count(chain.headers)} headers · syncing` : 'Synced') : 'Node status unavailable');
  text('verified', node ? count(inbound.filter(peer => peer.xbtverified).length) : '—');
  text('inbound-total', node ? `${count(inbound.length)} total inbound` : 'Peer data unavailable');
  text('outbound', node ? count(outbound.length) : '—');
  text('v2-total', node ? `${count(outbound.filter(peer => peer.v2_connection).length)} encrypted outbound` : 'Peer data unavailable');
  text('mempool', count(node?.mempool?.size));
  text('mempool-size', node ? `${bytes(node.mempool.bytes)} of transactions` : 'Transaction data unavailable');
  text('kicked', `Fork-proof disconnects ${count(node?.traffic?.spamcoinerskicked)}`);
  text('received', bytes(node?.traffic?.totalbytesrecv));
  text('sent', bytes(node?.traffic?.totalbytessent));
  text('storage', bytes(chain?.size_on_disk));
  text('storage-mode', chain ? (chain.pruned ? 'Pruned' : 'Archival') : '—');
  const datumLabel = datum?.Status || (snapshot.datum_status === 'unconfigured' ? 'Unconfigured' : 'Unavailable');
  status('datum-status', datumLabel, datum ? '' : 'error');
  for (const field of datumFields) field.textContent = datum?.[field.dataset.datum] || '—';
  renderPeers();
  if (connected && snapshot.managed && !snapshot.simulation) refreshWallet();
  if (snapshot.simulation) document.dispatchEvent(new CustomEvent('xbtd-simulation', { detail: snapshot }));
}

function renderControls(snapshot) {
  const managed = snapshot.managed;
  if (!managed) return;
  element('node-setup').hidden = managed.configured;
  element('node-controls').hidden = !managed.configured;
  element('dashboard-content').hidden = !managed.configured;
  element('dashboard-nav').hidden = !managed.configured;
  element('node-start').disabled = actionPending || managed.status !== 'stopped';
  element('node-stop').disabled = actionPending || managed.status !== 'running';
  if (!managed.configured) {
    element('peer-port').defaultValue = managed.peer_port;
    status('connection', 'Setup required', '');
    return;
  }
  const mode = managed.mode === 'pruned' ? 'Pruned' : 'Full archival';
  const label = managed.status === 'stopped' ? 'Stopped'
    : managed.status === 'stopping' ? 'Stopping'
    : snapshot.node ? 'Running' : 'Starting';
  text('node-state', managed.error || `${mode} · ${label}`);
  if (!snapshot.node || managed.status !== 'running') {
    status('connection', label, managed.error ? 'error' : '');
  }
  if (element('node-log-details').open) refreshNodeLog();
}

async function refreshNodeLog() {
  try {
    const response = await fetch('/api/node/log', { signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error('Log unavailable');
    const { log } = await response.json();
    text('node-log', log || 'No log entries yet.');
  } catch {
    text('node-log', 'Could not load the node log.');
  }
}

async function nodeAction(action, values = {}) {
  if (actionPending) return;
  actionPending = true;
  element('setup-submit').disabled = true;
  if (latest) renderControls(latest);
  element('control-error').hidden = true;
  try {
    const response = await fetch(`/api/node/${action}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(values), signal: AbortSignal.timeout(15000),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Node command failed.');
  } catch (error) {
    text('control-error', error.message);
    element('control-error').hidden = false;
  } finally {
    actionPending = false;
    element('setup-submit').disabled = false;
    if (latest) renderControls(latest);
    refresh();
  }
}

function renderWallet(snapshot) {
  const select = element('wallet-name');
  const names = snapshot.names ?? [];
  const wallet = snapshot.wallet;
  select.replaceChildren(...names.map(name => new Option(name, name)));
  select.hidden = names.length === 0;
  if (snapshot.selected) select.value = snapshot.selected;
  text('wallet-note', snapshot.error || (wallet
    ? `Checked through block ${count(wallet.height)}`
    : latest?.managed ? 'No wallets are loaded on this node.'
    : 'Load a wallet in xbtd Desktop, then refresh this view.'));
  for (const field of ['balance', 'confirmed', 'pending', 'immature']) {
    text(`wallet-${field}`, wallet?.[field] ?? '—');
  }
  const rows = element('wallet-rows');
  if (!wallet?.history?.length) {
    const cell = document.createElement('td');
    cell.colSpan = 5;
    cell.textContent = wallet ? 'No recent transactions' : 'No wallet history to display';
    const row = document.createElement('tr');
    row.append(cell);
    rows.replaceChildren(row);
    return;
  }
  rows.replaceChildren(...wallet.history.map(entry => {
    const row = document.createElement('tr');
    const date = entry.time ? new Date(entry.time * 1000).toLocaleString() : '—';
    const status = entry.immature ? 'Immature' : entry.confirmations > 0
      ? `${count(entry.confirmations)} conf.` : 'Pending';
    for (const value of [date, entry.category, entry.amount, status, entry.txid]) {
      row.insertCell().textContent = value;
    }
    return row;
  }));
}

async function refreshWallet() {
  if (walletLoading || latest?.simulation || (latest?.managed && (!latest.managed.configured || !latest.node))) return;
  walletLoading = true;
  const select = element('wallet-name');
  const button = element('wallet-refresh');
  select.disabled = button.disabled = true;
  try {
    const query = select.value ? `?name=${encodeURIComponent(select.value)}` : '';
    const response = await fetch(`/api/wallet${query}`, { signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw new Error('Wallet status unavailable');
    const wallet = await response.json();
    if (!latest?.simulation) renderWallet(wallet);
  } catch {
    text('wallet-note', 'Could not refresh wallet data.');
  } finally {
    select.disabled = button.disabled = false;
    walletLoading = false;
  }
}

async function refresh() {
  if (loading) return;
  loading = true;
  element('refresh').disabled = true;
  try {
    const response = await fetch('/api/status', { signal: AbortSignal.timeout(40000) });
    if (!response.ok) throw new Error('Dashboard status unavailable');
    render(await response.json());
    element('notice').hidden = true;
  } catch {
    status('connection', 'Dashboard offline', 'error');
    text('notice', 'Could not refresh. Any visible values are from the last successful update.');
    element('notice').hidden = false;
  } finally {
    loading = false;
    element('refresh').disabled = false;
  }
}

for (const button of buttons) {
  button.addEventListener('click', () => {
    direction = button.dataset.direction;
    for (const option of buttons) {
      option.setAttribute('aria-pressed', String(option === button));
    }
    renderPeers();
  });
}
element('refresh').addEventListener('click', refresh);
const setupForm = element('setup-form');
setupForm.addEventListener('change', () => {
  const pruned = setupForm.elements.mode.value === 'pruned';
  element('prune-field').hidden = !pruned;
  element('prune-target').disabled = !pruned;
  element('advertise-field').hidden = !element('public-listen').checked;
});
setupForm.addEventListener('submit', event => {
  event.preventDefault();
  nodeAction('setup', {
    mode: setupForm.elements.mode.value,
    prune_mib: element('prune-target').valueAsNumber,
    p2p_port: element('peer-port').valueAsNumber,
    public_listen: element('public-listen').checked,
    external_address: element('public-listen').checked ? element('advertise-address').value.trim() : '',
  });
});
element('node-start').addEventListener('click', () => nodeAction('start'));
element('node-stop').addEventListener('click', () => nodeAction('stop'));
element('node-log-details').addEventListener('toggle', event => {
  if (event.target.open) refreshNodeLog();
});
element('wallet-name').addEventListener('change', refreshWallet);
element('wallet-refresh').addEventListener('click', refreshWallet);
refresh();
refreshWallet();
setInterval(refresh, 5000);
setInterval(refreshWallet, 60000);
