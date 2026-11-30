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
    return row;
  }));
}

function render(snapshot) {
  latest = snapshot;
  const { node, datum } = snapshot;
  const peers = node?.peers ?? [];
  const inbound = peers.filter(peer => peer.inbound);
  const outbound = peers.filter(peer => !peer.inbound);
  const chain = node?.chain;
  status('connection', node ? 'Node connected' : 'Node unavailable', node ? 'ok' : 'error');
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
  if (walletLoading) return;
  walletLoading = true;
  const select = element('wallet-name');
  const button = element('wallet-refresh');
  select.disabled = button.disabled = true;
  try {
    const query = select.value ? `?name=${encodeURIComponent(select.value)}` : '';
    const response = await fetch(`/api/wallet${query}`, { signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw new Error('Wallet status unavailable');
    renderWallet(await response.json());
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
element('wallet-name').addEventListener('change', refreshWallet);
element('wallet-refresh').addEventListener('click', refreshWallet);
refresh();
refreshWallet();
setInterval(refresh, 5000);
setInterval(refreshWallet, 60000);
