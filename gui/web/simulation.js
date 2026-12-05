'use strict';

(() => {
  const get = id => document.getElementById(id);
  const fmt = new Intl.NumberFormat();
  const number = value => Number.isFinite(value) ? fmt.format(value) : '—';
  const timestamp = value => value ? new Date(value * 1000).toLocaleString() : '—';
  const money = satoshis => `${(satoshis / 100000000).toFixed(8)} XBT`;
  const tabs = [
    ['overview', 'Overview'], ['peers', 'Peers'], ['map', 'Node map'],
    ['settings', 'Settings'], ['logs', 'Logs'], ['wallet', 'Wallet'],
    ['activity', 'Activity'],
    ['datum', 'DATUM'], ['recorder', 'Mining Recorder'],
  ];
  let snapshot, active = 'overview', tabGeneration = 0, installed = false, wasConfigured;
  let gatewayView = 'overview', walletView = 'history';
  let mapped = { peers: [], stencil: [] }, selectedPeer, relaySource;
  let camera = { scale: 1, x: 0, y: 0 }, pointer;
  let mapPositions = [], transaction, currentWallet = null;
  let activityRelay = {};
  let setupControls, overview;
  const chosenOutputs = new Set();

  function make(tag, value, attributes = {}) {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = value;
    for (const [name, item] of Object.entries(attributes)) element.setAttribute(name, item);
    return element;
  }

  function button(label, action, attributes = {}) {
    const control = make('button', label, { type: 'button', ...attributes });
    control.addEventListener('click', () => execute(action));
    return control;
  }

  function details(target, fields) {
    get(target).replaceChildren(...Object.entries(fields).map(([name, value]) => {
      const item = make('div');
      item.append(make('dt', name), make('dd', value ?? '—'));
      return item;
    }));
  }

  function table(target, columns, records) {
    const shell = make('div', undefined, { class: 'table-scroll' });
    const grid = make('table');
    const heading = grid.createTHead().insertRow();
    for (const column of columns) heading.append(make('th', column, { scope: 'col' }));
    const body = grid.createTBody();
    for (const record of records) {
      const row = body.insertRow();
      for (const value of record) {
        const cell = row.insertCell();
        if (value instanceof Node) cell.append(value);
        else cell.textContent = value ?? '—';
      }
    }
    if (!records.length) {
      const cell = body.insertRow().insertCell();
      cell.colSpan = columns.length;
      cell.textContent = 'No rows to display.';
    }
    shell.append(grid);
    get(target).replaceChildren(shell);
  }

  function feedback(message) {
    const modal=get('sim-dialog');
    if (modal.open) {
      modal.querySelector('[data-dialog-message]')?.remove();
      if (message) modal.append(make('p',message,{'data-dialog-message':'',class:'sim-feedback',role:'status'}));
      return;
    }
    get('sim-feedback').textContent = message;
    get('sim-feedback').hidden = !message;
  }

  async function execute(action) {
    try { await action(); } catch (error) {
      const modal=get('sim-dialog');
      if (modal.open) {
        const old=modal.querySelector('[data-dialog-error]');
        if (old) old.remove();
        modal.append(make('p',error.message,{'data-dialog-error':'',class:'notice',role:'status'}));
      } else feedback(error.message);
    }
  }

  async function api(name, values) {
    const response = await fetch(name.startsWith('/') ? name : `/api/sim/${name}`, values === undefined
      ? { signal: AbortSignal.timeout(20000) }
      : { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(values), signal: AbortSignal.timeout(20000) });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || 'Simulation request failed.');
    return payload;
  }

  function panel(name) {
    if (name === 'overview') return overview;
    if (['peers', 'datum'].includes(name)) return get(name);
    return get(`sim-${name}`);
  }

  const loaders = {
    map: loadMap, settings: loadSettings, logs: loadLogs, wallet: loadWallet,
    activity: loadActivity,
    datum: loadDatum, recorder: loadRecorder,
  };

  function selectTab(name, focus = false) {
    active = name;
    tabGeneration++;
    feedback('');
    for (const [key] of tabs) {
      const selected = key === name;
      panel(key).hidden = !selected;
      const control = get(`sim-tab-${key}`);
      control.setAttribute('aria-selected', String(selected));
      control.tabIndex = selected ? 0 : -1;
      if (focus && selected) control.focus();
    }
    if (loaders[name]) execute(loaders[name]);
  }

  function setUp() {
    installed = true;
    document.body.dataset.simulation = 'true';
    const navigation = get('sim-tabs');
    navigation.setAttribute('role', 'tablist');
    setupControls = get('node-controls');
    overview = make('section', undefined, { id: 'sim-overview', 'aria-label': 'Overview' });
    // Keep the shared status metrics and controls in the simulated Overview.
    const metrics = document.querySelector('.metrics');
    const traffic = document.querySelector('[aria-labelledby="traffic-heading"]');
    overview.append(setupControls, metrics, traffic);
    get('sim-panels').prepend(overview);
    get('sim-panels').prepend(get('peers'), get('datum'));
    get('dashboard-content').hidden = true;
    const overviewInfo = make('dl', undefined, { id: 'sim-overview-detail', class: 'sim-detail sim-body' });
    const infoPanel = make('section', undefined, { class: 'panel sim-panel' });
    infoPanel.append(overviewInfo);
    overview.append(infoPanel);
    const controls = setupControls.querySelector('.wallet-actions');
    controls.append(button('Restart node', async () => {
      await api('/api/node/restart', {});
      feedback('Simulated node restarted.');
      refresh();
    }), button('Try first-run setup', async () => {
      await api('settings', {action:'setup'});
      refresh();
    }));
    setupControls.querySelector('details').hidden = true;
    for (const [key, label] of tabs) {
      const control = button(label, () => selectTab(key), { id: `sim-tab-${key}`, role: 'tab',
        'aria-controls': panel(key).id });
      navigation.append(control);
      panel(key).setAttribute('role', 'tabpanel');
      panel(key).setAttribute('aria-labelledby', control.id);
    }
    navigation.addEventListener('keydown', event => {
      const i = tabs.findIndex(([key]) => key === active);
      let target;
      if (event.key === 'ArrowRight') target = (i+1) % tabs.length;
      else if (event.key === 'ArrowLeft') target = (i-1+tabs.length) % tabs.length;
      else if (event.key === 'Home') target = 0;
      else if (event.key === 'End') target = tabs.length-1;
      else return;
      event.preventDefault();
      selectTab(tabs[target][0], true);
    });

    const peerBar = make('div', undefined, { class: 'sim-body sim-inline' });
    const peerText = make('span', 'Select an inbound or outbound peer.', { id: 'sim-selected-peer' });
    peerBar.append(peerText, button('Use selected peer for sync', () => selectSyncPeer(),
      { id: 'sim-sync-peer', disabled: '' }),
    button('Show on map', () => selectTab('map'), { id: 'sim-peer-on-map', disabled: '' }));
    get('peers').append(peerBar);
    get('peer-rows').addEventListener('click', event => selectPeerRow(event));
    get('peer-rows').addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectPeerRow(event); }
    });

    const datumControls = make('div', undefined, { class: 'sim-body sim-inline' });
    datumControls.append(button('Start or connect DATUM', () => service('datum', 'start')),
      button('Stop DATUM', () => service('datum', 'stop')),
      button('Configure DATUM', () => datumDialog(false)),
      button('Import DATUM configuration', () => datumDialog(true)));
    const datumNav = make('div', undefined, { class: 'sim-body sim-inline', id: 'sim-datum-nav' });
    for (const [value,label] of [['overview','Overview'],['miners','Miners'],['coinbaser','Coinbaser']]) {
      datumNav.append(button(label, () => { gatewayView=value; return loadDatum(); },
        { 'data-gateway-view': value }));
    }
    const datumTable = make('div', undefined, { id: 'sim-datum-table' });
    get('datum').prepend(datumControls, datumNav);
    get('datum').append(datumTable);
    setupWallet();

    for (const control of document.querySelectorAll('[data-sim-action]')) {
      control.addEventListener('click', () => execute(() => service(...control.dataset.simAction.split(':'))));
    }
    get('sim-settings-form').addEventListener('submit', event => {
      event.preventDefault();
      execute(saveNodeSettings);
    });
    get('sim-relay-map').addEventListener('click', () => {
      const peer = snapshot.node?.peers.find(item => item.addr === relaySource);
      if (peer) { selectedPeer = peer.id; selectTab('map'); }
    });
    bindMap();
    navigation.hidden = false;
    get('sim-panels').hidden = false;
    get('sim-reference').hidden = false;
    selectTab('overview');
  }

  document.addEventListener('xbtd-simulation', ({detail}) => {
    snapshot = detail;
    if (!installed) setUp();
    get('dashboard-content').hidden = true;
    get('sim-panels').hidden = !detail.managed.configured;
    get('sim-tabs').hidden = !detail.managed.configured;
    if (!detail.managed.configured && wasConfigured !== false) {
      const archive = get('setup-form').querySelector('[value="archival"]');
      archive.checked = detail.managed.mode === 'archival';
      archive.dispatchEvent(new Event('change', {bubbles:true}));
    }
    wasConfigured = detail.managed.configured;
    get('sim-tip').textContent = number(detail.reference_tip.height);
    get('sim-hash').textContent = detail.reference_tip.hash || 'Waiting for the live archive';
    details('sim-overview-detail', {
      'Best block hash': detail.reference_tip.hash, 'Median block time': timestamp(detail.node?.chain?.mediantime),
      'XBT identity': 'Mainnet reference archive', 'Node profile': detail.managed.mode === 'pruned' ? 'Pruned simulation' : 'Full archival simulation',
      'RPC access': 'Read-only reference', 'Live inbound peers': detail.node?.peers.filter(peer => peer.inbound).length,
    });
  });

  function selectPeerRow(event) {
    const row = event.target.closest('[data-peer-id]');
    if (!row) return;
    selectedPeer = Number(row.dataset.peerId);
    const peer = snapshot.node?.peers.find(item => item.id === selectedPeer);
    get('sim-selected-peer').textContent = peer
      ? `${peer.addr} · ${peer.subver} · Height ${number(peer.currentheight ?? peer.startingheight)} · ${number(peer.bytesrecv)} bytes received`
      : 'Peer no longer connected.';
    get('sim-sync-peer').disabled = !peer;
    get('sim-peer-on-map').disabled = !peer;
  }

  async function selectSyncPeer() {
    await api('settings', {action:'sync', peer:selectedPeer});
    feedback(`Peer ${selectedPeer} selected for simulated sync.`);
  }

  const settingsLabels = {
    network:'Network', data_root:'Demo data root', p2p_port:'Peer port', rpc_port:'Local RPC port', max_peers:'Maximum connections',
    max_outbound:'Automatic outbound peers', cache_mib:'UTXO cache (MiB)', prune_mib:'Prune target (MiB)',
    poll_seconds:'Dashboard refresh (seconds)', listen:'Listen for incoming peers',
    public_listen:'Allow connections from outside this computer', external_address:'Advertised peer address',
    dns_seed:'Discover peers using DNS seeds', tx_index:'Maintain transaction index',
    v2_transport:'Enable encrypted v2 peer transport', descriptor_wallets:'Enable local descriptor wallets',
    connect_only:'Connect only to explicit peers', proxy:'SOCKS5 proxy', peers:'Explicit peers',
    log_level:'Log verbosity', blocks_only:'Blocks only', reject_nonstandard:'Reject nonstandard transactions',
    reject_replacement:'Reject replace-by-fee (RBF) transactions', reject_fake_outputs:'Count data disguised as output hashes or keys',
    reject_dead_branches:'Count data in unreachable script branches', reject_bare_envelopes:'Count bare data envelopes',
    reject_fake_multisig:'Count unproven multisig keys as data', reject_token_messages:'Reject JSON and Omni token messages',
  };

  function inputs(target, values, labels = {}) {
    target.replaceChildren(...Object.entries(values).map(([key,value]) => {
      const label = make('label', undefined, { class: typeof value === 'boolean' ? 'field-check' : 'node-field' });
      let control;
      if (key === 'network' || key === 'log_level') {
        control=make('select', undefined, {name:key});
        const choices=key==='network' ? ['mainnet','testnet4','regtest'] : ['trace','debug','info','warn','error'];
        for (const choice of choices) control.append(new Option(choice,choice));
        control.value=value;
      } else if (key==='peers') {
        control=make('textarea',undefined,{name:key,rows:'3'});
        control.value=value;
      } else {
        control=make('input',undefined,{name:key,type:typeof value==='boolean'?'checkbox':typeof value==='number'?'number':'text'});
        if (typeof value==='boolean') control.checked=value;
        else control.value=value;
      }
      const description=make('span',labels[key] || key.replaceAll('_',' '));
      if (typeof value==='boolean') label.append(control,description);
      else label.append(description,control);
      return label;
    }));
  }

  function formValues(form) {
    const values={};
    for (const input of form.querySelectorAll('[name]')) {
      values[input.name]=input.type==='checkbox'?input.checked:input.type==='number'?input.valueAsNumber:input.value;
    }
    return values;
  }

  async function loadSettings() {
    const generation=tabGeneration, result=await api('settings');
    if (generation!==tabGeneration) return;
    inputs(get('sim-settings-fields'), result.values, settingsLabels);
  }

  async function saveNodeSettings() {
    await api('settings',{action:'save',values:formValues(get('sim-settings-form'))});
    feedback('Simulation settings saved.');
    refresh();
  }

  async function loadLogs() {
    const result=await api('/api/node/log');
    get('sim-node-log').textContent=result.log || 'No log entries.';
  }

  async function service(name, action) {
    await api(name,{action});
    if (active===name && loaders[name]) await loaders[name]();
    refresh();
    feedback(`${action === 'clear' ? 'Log view cleared' : 'Demo service updated'}.`);
  }

  async function loadDatum() {
    const data=await api('datum');
    for (const control of get('sim-datum-nav').children) control.setAttribute('aria-pressed', String(control.dataset.gatewayView===gatewayView));
    get('datum').querySelectorAll('dl.details, .datum-details').forEach(item => {
      item.hidden=gatewayView!=='overview';
    });
    get('sim-datum-table').hidden=gatewayView==='overview';
    if (gatewayView==='miners') table('sim-datum-table',['Miner','Host','Hashrate','Estimate age','Coinbase'],
      data.miners.map(miner=>[miner.name,miner.host,`${miner.hashrate} TH/s`,`${miner.age}s`,data.values.payout]));
    if (gatewayView==='coinbaser') table('sim-datum-table',['Amount','Payout address'],
      data.outputs.map(output=>[output.amount,output.address]));
  }

  function dialog(title, content) {
    const modal=get('sim-dialog');
    modal.querySelector('[data-dialog-error]')?.remove();
    modal.querySelector('[data-dialog-message]')?.remove();
    get('sim-dialog-title').textContent=title;
    get('sim-dialog-body').replaceChildren(content);
    if (!modal.open) modal.showModal();
  }

  function dialogForm(label, callback) {
    const form=make('form',undefined,{class:'sim-form'});
    form.append(make('button',label,{type:'submit',class:'primary'}));
    form.addEventListener('submit',event=>{
      event.preventDefault();
      execute(()=>callback(form));
    });
    return form;
  }

  async function datumDialog(load) {
    const form=dialogForm(load?'Import configuration':'Save configuration',async current=>{
      const values=load? (current.elements.file.files[0] && JSON.parse(await current.elements.file.files[0].text()))
        : formValues(current);
      if (!values) throw new Error('Choose a demo configuration file.');
      await api('datum',{action:load?'import':'save',values});
      get('sim-dialog').close();
      await loadDatum();
      refresh();
      feedback('Demo DATUM configuration saved.');
    });
    if (load) {
      const label=make('label','Demo configuration JSON');
      label.append(make('input',undefined,{type:'file',name:'file',accept:'application/json,.json',required:''}));
      form.prepend(label);
    } else {
      const fields=make('div',undefined,{class:'sim-form-fields'});
      inputs(fields,(await api('datum')).values);
      form.prepend(fields);
    }
    dialog(load?'Import DATUM configuration':'Configure DATUM',form);
  }

  async function loadActivity() {
    const data=await api('activity');
    activityRelay=data.relay;
    details('sim-discovery', Object.fromEntries(Object.entries(data.discovery).filter(([,value])=>typeof value==='number')));
    details('sim-fees',Object.fromEntries(Object.entries(data.fees).map(([range,value])=>[`${range} sat/vB`,number(value)])));
    get('sim-retention').textContent=`Reference archive retains full history through block ${number(data.tip)}.`;
    const blocks=get('sim-activity-blocks');
    blocks.replaceChildren(...data.blocks.map(block=>{
      const card=button('',()=>{
        for (const item of blocks.children) item.setAttribute('aria-pressed',String(item===card));
        showRelay(block);
      },{class:'sim-block-card','aria-label':`Block ${block.height}`,'aria-pressed':'false'});
      card.append(make('span','Block'),make('strong',number(block.height)),
        make('time',timestamp(block.time),{datetime:new Date(block.time*1000).toISOString()}),
        make('code',block.hash.slice(0,12)+'…'+block.hash.slice(-8)));
      return card;
    }));
    chart(get('sim-activity-chart'),data.samples.map(sample=>sample.height),
      `Validated height · ${number(data.samples.at(-1)?.height)}`,data.disk.length?`${data.disk.length} recent UTXO cache events`:'No recent UTXO cache events');
    get('sim-disk-events').replaceChildren(...data.disk.slice(-5).reverse().map(
      ([time,message])=>make('li',`${timestamp(time)} · ${message}`)));
    if (data.blocks[0]) {
      blocks.firstElementChild.setAttribute('aria-pressed','true');
      showRelay(data.blocks[0]);
    } else {
      blocks.append(make('p','Recent blocks are unavailable from the reference node.'));
      get('sim-relay').textContent='';
      get('sim-relay-map').disabled=true;
    }
  }

  function chart(canvas, values, title, caption) {
    const ctx=canvas.getContext('2d');
    const {width,height}=canvas;
    ctx.fillStyle='#121315'; ctx.fillRect(0,0,width,height);
    ctx.fillStyle='#dedfe2'; ctx.font='15px system-ui'; ctx.fillText(title,15,23);
    ctx.fillStyle='#a5a8af'; ctx.fillText(caption,15,height-10);
    if (!values.length) return;
    const low=Math.min(...values), range=Math.max(1,Math.max(...values)-low);
    ctx.strokeStyle='#c6c9d1'; ctx.lineWidth=2; ctx.beginPath();
    values.forEach((value,i)=>{
      const x=20+i*(width-40)/Math.max(1,values.length-1);
      const y=height-38-(value-low)*(height-75)/range;
      if (i) ctx.lineTo(x,y); else ctx.moveTo(x,y);
    });
    ctx.stroke();
  }

  function showRelay(block) {
    const row=activityRelay[block.hash];
    relaySource=row?.[4];
    const detail=row?`Received from ${row[4]} · validation took ${number(row[6]-row[5])} ms`
      :'Relay timing unavailable for this block.';
    get('sim-relay').textContent=`Block ${number(block.height)} · ${detail}`;
    get('sim-relay-map').disabled=!snapshot.node?.peers.some(peer=>peer.addr===relaySource);
  }

  async function loadRecorder() {
    const data=await api('recorder');
    details('sim-recorder-data',{'Latest demo job':data.job,'Configured demo payout':data.payout});
    get('sim-recorder-events').replaceChildren(...data.events.map(event=>{
      const row=make('li');
      row.append(button(`${timestamp(event.time)} · ${event.kind}`,()=>{
        get('sim-recorder-event').textContent=event.message;
      }));
      return row;
    }));
    get('sim-recorder-event').textContent=data.events[0]?.message || 'No events recorded.';
  }

  function setupWallet() {
    const picker=get('sim-wallet-picker');
    picker.addEventListener('change',()=>{if(picker.value) execute(()=>walletAction({action:'select',name:picker.value}));});
    const actions = {
      'sim-create-wallet':()=>newWallet('create'),
      'sim-watch-wallet':()=>newWallet('watch'),
      'sim-restore-wallet':()=>newWallet('restore'),
      'sim-wallet-add-seed':()=>demoKeyDialog('Add seed phrase',()=>walletAction({action:'attach'})),
      'sim-wallet-import-data':()=>demoKeyDialog('Import demo descriptor',()=>walletAction({action:'import'})),
      'sim-wallet-receive':()=>receiveDialog(),
      'sim-wallet-send':()=>prepareDialog(false),
      'sim-wallet-relay':()=>signedReview(),
      'sim-wallet-refresh':()=>loadWallet(),
      'sim-open-sample':()=>openSampleWallet(),
    };
    for (const [id,action] of Object.entries(actions)) {
      const control=get(id);
      control.addEventListener('click',()=>{
        const menu=control.closest('details');
        if(menu) menu.open=false;
        execute(action);
      });
    }
    for (const control of get('sim-wallet-nav').children) {
      control.addEventListener('click',()=>{walletView=control.dataset.walletView; renderDemoWallet();});
    }
  }

  const walletOpen = new Set();
  let walletHidden = false, walletRevision = 0, walletBusy = false;

  async function openSampleWallet() {
    const name='Sample mining wallet';
    await walletAction(currentWallet?.names.includes(name)
      ? {action:'select',name} : {action:'restore',name,funded:true});
  }

  async function loadWallet() {
    if(walletBusy) return;
    const revision=walletRevision;
    const data=await api('/api/wallet');
    if(revision===walletRevision) updateWallet(data);
  }

  async function walletAction(values) {
    if(walletBusy) throw new Error('Wait for the current wallet action to finish.');
    walletBusy=true;
    walletRevision++;
    try {
      const data=await api('wallet',values);
      if(values.action==='select'||values.action==='create'||values.action==='restore'||values.action==='watch'){
        walletView='history';
        walletHidden=false;
      }
      if(data.transaction) transaction=data.transaction;
      updateWallet(data);
      return data;
    } finally {
      walletBusy=false;
    }
  }

  function updateWallet(data) {
    if(currentWallet?.selected!==data.selected) {
      transaction=null;
      chosenOutputs.clear();
    }
    currentWallet=data;
    if (!walletHidden && data.selected) walletOpen.add(data.selected);
    renderDemoWallet();
  }

  async function closeWalletTab(name) {
    const data=currentWallet;
    walletOpen.delete(name);
    if(data.selected!==name || walletHidden) {
      renderDemoWallet();
      return;
    }
    const next=walletOpen.values().next().value;
    if(next) await walletAction({action:'select',name:next});
    else {
      walletHidden=true;
      transaction=null;
      chosenOutputs.clear();
      renderDemoWallet();
    }
  }

  function renderDemoWallet() {
    if (!currentWallet) return;
    const data=currentWallet;
    const open=get('sim-wallet-picker');
    open.replaceChildren(new Option('Open wallet…',''),...data.names.map(name=>new Option(name,name)));
    get('sim-open-wallets').replaceChildren(...[...walletOpen].map(name=>{
      const item=make('span',undefined,{class:'sim-wallet-tab'});
      item.append(button(name,()=>walletAction({action:'select',name}),{'aria-pressed':String(data.selected===name&&!walletHidden)}),
        button('×',()=>closeWalletTab(name),{'aria-label':`Close ${name} tab`}));
      return item;
    }));
    const wallet=walletHidden?null:data.wallet;
    get('sim-wallet-empty').hidden=Boolean(wallet);
    get('sim-wallet-active').hidden=!wallet;
    if(!wallet) return;
    get('sim-wallet-title').textContent=data.selected;
    get('sim-wallet-kind').textContent=wallet.local?'Local signing · Demo wallet':'Watch-only · Demo wallet';
    get('sim-wallet-add-seed').disabled=wallet.local;
    get('sim-wallet-relay').disabled=transaction?.state!=='signed';
    get('sim-wallet-send').disabled=!wallet.outputs.some(out=>out.status==='confirmed');
    get('sim-balance-total').textContent=wallet.balance;
    for(const type of ['confirmed','pending','immature']) get('sim-balance-'+type).textContent=wallet[type];
    for(const control of get('sim-wallet-nav').children)
      control.setAttribute('aria-pressed',String(control.dataset.walletView===walletView));
    const history=get('sim-history-table'), outputs=get('sim-outputs'), maturity=get('sim-maturity');
    history.hidden=walletView!=='history'; outputs.hidden=walletView!=='outputs'; maturity.hidden=walletView!=='maturity';
    if(walletView==='history') renderDemoHistory(wallet);
    if(walletView==='outputs') renderDemoOutputs(wallet);
    if(walletView==='maturity') renderDemoMaturity(wallet);
  }

  function renderDemoHistory(wallet) {
    table('sim-history-table',['Date','Type','Amount','Status','Transaction ID'],wallet.history.map(item=>{
      const label=item.immature?'Immature':item.confirmations?`${item.confirmations} conf.`:'Pending';
      const badge=make('span',label,{class:'wallet-tx-status'});
      const hash=button(item.txid.slice(0,12)+'…',()=>showDemoTransaction(item),{class:'wallet-tx-id','aria-label':`View transaction ${item.txid}`});
      const description=button(item.category,()=>showDemoTransaction(item),{class:'wallet-tx-type'});
      return [timestamp(item.time),description,item.amount,badge,hash];
    }));
    if(!wallet.history.length) {
      get('sim-history-table').querySelector('tbody td').textContent='No transactions yet.';
    }
  }

  function showDemoTransaction(item) {
    const body=make('dl',undefined,{class:'sim-detail',id:'sim-history-inspection'});
    dialog('Transaction details',body);
    details('sim-history-inspection',{
      Type:item.category,Amount:item.amount,Confirmations:item.confirmations,
      Date:timestamp(item.time),'Transaction ID':item.txid,
    });
  }

  function renderDemoOutputs(wallet) {
    const outputs=get('sim-outputs');
    const controls=make('div',undefined,{class:'sim-inline wallet-selection'});
    controls.append(make('p',undefined,{id:'sim-selection-label'}),
      button('Send selected',()=>prepareDialog(true),{id:'sim-send-selected'}));
    outputs.replaceChildren(make('div',undefined,{id:'sim-outputs-table'}),controls);
    for (const chosen of chosenOutputs) if(!wallet.outputs.some(out=>out.outpoint===chosen)) chosenOutputs.delete(chosen);
    table('sim-outputs-table',['Select','Amount','Status','Confirmations','Outpoint'],wallet.outputs.map(out=>{
      const checkbox=make('input',undefined,{type:'checkbox','aria-label':`Select ${money(out.sats)}`});
      checkbox.disabled=out.status!=='confirmed';
      checkbox.checked=chosenOutputs.has(out.outpoint);
      checkbox.addEventListener('change',()=>{
        if(checkbox.checked) chosenOutputs.add(out.outpoint); else chosenOutputs.delete(out.outpoint);
        showSelection(wallet);
      });
      const text=make('code',out.outpoint,{title:out.outpoint,class:'wallet-outpoint'});
      return [checkbox,money(out.sats),out.status,out.confirmations,text];
    }));
    showSelection(wallet);
  }

  function renderDemoMaturity(wallet) {
    const maturity=get('sim-maturity');
    const chartNode=make('canvas',undefined,{width:'720',height:'135','aria-label':'Demo coinbase maturity'});
    const rows=make('div',undefined,{id:'sim-maturity-table'});
    maturity.replaceChildren(chartNode,rows);
    const rewards=wallet.outputs.filter(out=>out.maturity);
    const tip=snapshot.reference_tip.height;
    chart(chartNode,rewards.map(out=>Math.max(0,out.maturity-tip)),'Demo coinbase maturity',
      rewards.length?`Next unlock at block ${number(rewards[0].maturity)}`:'No immature rewards');
    table('sim-maturity-table',['Reward','Maturity height','Blocks remaining'],
      rewards.map(out=>[money(out.sats),number(out.maturity),number(Math.max(0,out.maturity-tip))]));
  }

  function showSelection(wallet) {
    const total=wallet.outputs.reduce((sum,out)=>sum+(chosenOutputs.has(out.outpoint)?out.sats:0),0);
    get('sim-selection-label').textContent=`${chosenOutputs.size} selected · ${money(total)}`;
    get('sim-send-selected').disabled=!chosenOutputs.size;
  }

  async function receiveDialog(regenerate=false) {
    let value=currentWallet?.wallet?.address;
    if(!value || regenerate) value=(await walletAction({action:'receive'})).wallet.address;
    const body=make('div',undefined,{class:'sim-form'});
    const field=make('input',undefined,{id:'sim-wallet-address',readonly:'','aria-label':'Demo receive address',value});
    const controls=make('div',undefined,{class:'sim-inline'});
    controls.append(button('Copy address',()=>copy(value)),button('Show QR',()=>showQR('Demo receive address',value,()=>receiveDialog())),
      button('New address',()=>receiveDialog(true)));
    body.append(make('p','Demo receive address'),field,controls);
    dialog('Receive XBT',body);
  }

  function newWallet(type) {
    const title={create:'Create wallet',watch:'Create watch-only wallet',restore:'Open from seed phrase'}[type];
    const form=dialogForm(title,async current=>{
      await walletAction({action:type,name:current.elements.walletName.value,funded:current.elements.funded.checked});
      get('sim-dialog').close();
      feedback('Demo wallet opened.');
    });
    const name=make('label','Wallet name');
    name.append(make('input',undefined,{name:'walletName',maxlength:'40',required:''}));
    const seeded=make('label',undefined,{class:'field-check'});
    const funded=make('input',undefined,{type:'checkbox',name:'funded'});
    funded.checked=type==='restore';
    seeded.append(funded,make('span','Add test funds and a mining reward'));
    form.prepend(name,seeded);
    if(type==='restore') form.prepend(make('p','The simulation uses a sample seed. Leave your real recovery phrase out of this preview.'));
    if(type==='watch') form.prepend(make('p','Uses a demo public descriptor and simulates signing with an external wallet.'));
    dialog(title,form);
  }

  function demoKeyDialog(title,action) {
    const form=dialogForm('Use sample data',async()=>{
      await action();
      get('sim-dialog').close();
      feedback('Demo wallet updated.');
    });
    form.prepend(make('p','This preview uses test data. Leave real recovery phrases and descriptors in your wallet.'));
    dialog(title,form);
  }

  function prepareDialog(selected) {
    const wallet=currentWallet?.wallet;
    if(!wallet || walletHidden) throw new Error('Open a demo wallet first.');
    if(selected && !chosenOutputs.size) throw new Error('Select one or more confirmed outputs.');
    const form=dialogForm('Review transaction',async current=>{
      const request={action:'prepare',recipient:current.elements.recipient.value,
        amount:current.elements.amount.value,fee_rate:current.elements.fee.value,
        outputs:selected?[...chosenOutputs]:[]};
      await walletAction(request);
      reviewTransaction();
    });
    const field=(caption,attributes)=>{
      const label=make('label',caption);
      label.append(make('input',undefined,attributes));
      return label;
    };
    const recipient=field('Demo recipient',{name:'recipient',type:'text',value:'demo-xbt-recipient',required:''});
    const amount=field('Amount (XBT)',{name:'amount',type:'number',min:'0.00000001',step:'0.00000001',value:'0.01',required:''});
    const fee=field('Fee rate (sat/vB)',{name:'fee',type:'number',min:'1',max:'1000',value:'2',required:''});
    const shortcuts=make('div',undefined,{class:'sim-inline'});
    shortcuts.append(button('Max',()=>{
      const available=wallet.outputs.filter(out=>out.status==='confirmed'&&(!selected||chosenOutputs.has(out.outpoint)));
      const rate=Number(form.elements.fee.value)||1;
      form.elements.amount.value=(Math.max(0,available.reduce((sum,out)=>sum+out.sats,0)-(10+68*available.length+62)*rate)/100000000).toFixed(8);
    }),button('Use demo QR recipient',()=>{form.elements.recipient.value='demo-xbt-scanned';}));
    form.prepend(recipient,amount,fee,shortcuts);
    dialog(selected?'Send selected outputs':'Prepare send',form);
  }

  function reviewTransaction() {
    const packet=`demo-psbt-${transaction.id}`;
    const content=make('div',undefined,{class:'sim-form'});
    content.append(make('p',`${money(transaction.amount)} to ${transaction.recipient}`),
      make('p',`Fee ${money(transaction.fee)} · Change ${money(transaction.change)} · ${transaction.inputs.length} inputs`));
    const actions=make('div',undefined,{class:'sim-inline'});
    actions.append(button('Copy PSBT',()=>copy(packet)),button('Show PSBT QR',()=>showQR('Demo PSBT QR',packet,reviewTransaction)),
      button('Import demo signed PSBT',()=>signTransaction('import-signed')));
    if(currentWallet?.wallet?.local) actions.append(button('Sign locally',()=>signTransaction('sign')));
    content.append(actions);
    dialog('Review demo transaction',content);
  }

  async function signTransaction(action) {
    await walletAction({action,id:transaction.id});
    signedReview();
  }

  function signedReview() {
    if(transaction?.state!=='signed') throw new Error('Prepare and sign a demo transaction first.');
    const content=make('div',undefined,{class:'sim-form'});
    content.append(make('p',`Demo payment of ${money(transaction.amount)} to ${transaction.recipient}. Fee: ${money(transaction.fee)}.`),
      button('Relay demo transaction',async()=>{
        await walletAction({action:'relay',id:transaction.id});
        transaction=null;
        chosenOutputs.clear();
        get('sim-dialog').close();
        feedback('Demo transaction added to history. No transaction was sent to the network.');
      }));
    dialog('Relay signed demo transaction',content);
  }

  async function copy(value) {
    if(!value) throw new Error('Generate demo data first.');
    await navigator.clipboard.writeText(value);
    feedback('Copied.');
  }

  async function showQR(title,value,back) {
    if(!value) throw new Error('Generate demo data first.');
    const {matrix}=await api(`qr?value=${encodeURIComponent(value)}`);
    const size=matrix.length*5;
    const canvas=make('canvas',undefined,{width:size,height:size,'aria-label':title,class:'sim-qr'});
    const ctx=canvas.getContext('2d');
    ctx.fillStyle='#fff'; ctx.fillRect(0,0,size,size); ctx.fillStyle='#000';
    matrix.forEach((row,y)=>row.forEach((on,x)=>{if(on) ctx.fillRect(x*5,y*5,5,5);}));
    const panel=make('div',undefined,{class:'sim-form'});
    panel.append(canvas,make('code',value),button('Copy',()=>copy(value)));
    if(back) panel.append(button('Back',back));
    dialog(title,panel);
  }

  async function loadMap() {
    mapped=await api('map');
    const count=mapped.peers.filter(peer=>peer.location).length;
    get('sim-map-note').textContent=mapped.geoip?`${count} mapped · ${mapped.peers.length-count} without a location`:'Local GeoIP database unavailable.';
    const picker=get('sim-map-peer');
    picker.replaceChildren(new Option('Choose a peer…',''),...mapped.peers.map(peer=>
      new Option(`${peer.inbound?'Inbound':'Outbound'} · ${peer.addr}`,peer.id)));
    picker.value=selectedPeer ?? '';
    showMapPeer();
  }

  function showMapPeer() {
    const peer=mapped.peers.find(item=>item.id===selectedPeer);
    details('sim-peer-detail',peer?{'Peer':peer.addr,'Client':peer.subver,
      'Approximate location':peer.location?.name,'Transport':peer.v2_connection?'v2':'v1',
      'Fork proof':peer.inbound?(peer.xbtverified?'Verified':'Pending'):'—',
      'Received (bytes)':number(peer.bytesrecv),'Sent (bytes)':number(peer.bytessent)}:{});
    get('sim-map-peer').value=peer?.id ?? '';
    drawMap();
  }

  const centers=[[181,-95],[549,85]];
  function project(lat,lon) {
    const latitude=lat*Math.PI/180;
    for(const [center,meridian] of centers){
      const delta=((lon-meridian+540)%360-180)*Math.PI/180;
      if(Math.abs(delta)<=Math.PI/2) return [center+166*Math.cos(latitude)*Math.sin(delta),181-166*Math.sin(latitude)];
    }
    return null;
  }

  function drawMap() {
    const canvas=get('sim-globe');
    const ctx=canvas.getContext('2d');
    ctx.setTransform(1,0,0,1,0,0); ctx.fillStyle='#121315'; ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.setTransform(camera.scale,0,0,camera.scale,camera.x,camera.y);
    ctx.font='10px monospace';
    centers.forEach(([center],i)=>{
      const gradient=ctx.createRadialGradient(center,181,10,center,181,166);
      gradient.addColorStop(0,'#2c3037');gradient.addColorStop(1,'#17191e');
      ctx.fillStyle=gradient;ctx.beginPath();ctx.arc(center,181,166,0,2*Math.PI);ctx.fill();
      ctx.strokeStyle='#515660';ctx.stroke();
      ctx.fillStyle='#777d89';
      mapped.stencil.slice(i*31,i*31+31).forEach((line,row)=>ctx.fillText(line,center-165,19+row*11));
    });
    mapPositions=[];
    for(const peer of mapped.peers){
      if(!peer.location) continue;
      const position=project(peer.location.lat,peer.location.lon);
      if(!position) continue;
      const [x,y]=position;
      mapPositions.push([peer.id,x,y]);
      ctx.fillStyle=peer.inbound?'#e5e7ec':'#9c9fa7';
      ctx.beginPath();ctx.arc(x,y,peer.id===selectedPeer?7:4,0,2*Math.PI);ctx.fill();
      const pulses=get('sim-pulses').value;
      if(peer.id===selectedPeer||peer.syncnode||pulses==='all'||(pulses==='relay'&&peer.txrelaycount)){
        ctx.strokeStyle=peer.id===selectedPeer?'#ffffff':peer.syncnode?'#91bcff':'#dfb3ff';
        ctx.beginPath();ctx.arc(x,y,10,0,2*Math.PI);ctx.stroke();
      }
    }
  }

  function bindMap() {
    const canvas=get('sim-globe');
    const position=event=>{
      const box=canvas.getBoundingClientRect();
      return [(event.clientX-box.left)*canvas.width/box.width,(event.clientY-box.top)*canvas.height/box.height];
    };
    canvas.addEventListener('pointerdown',event=>{
      pointer={origin:position(event),camera:{...camera}};
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener('pointermove',event=>{
      if(!pointer) return;
      const [x,y]=position(event);
      camera.x=pointer.camera.x+x-pointer.origin[0];camera.y=pointer.camera.y+y-pointer.origin[1];
      drawMap();
    });
    canvas.addEventListener('pointerup',event=>{
      if(!pointer) return;
      const [x,y]=position(event);
      if(Math.hypot(x-pointer.origin[0], y-pointer.origin[1])<5){
        const nearest=mapPositions.find(([,px,py])=>Math.hypot(x-(px*camera.scale+camera.x),y-(py*camera.scale+camera.y))<13);
        if(nearest) { selectedPeer=nearest[0]; showMapPeer(); }
      }
      pointer=null;
    });
    canvas.addEventListener('pointercancel',()=>{pointer=null;});
    canvas.addEventListener('wheel',event=>{
      event.preventDefault();
      const [x,y]=position(event), previous=camera.scale;
      camera.scale=Math.min(4,Math.max(.8,previous*Math.exp(-event.deltaY*.002)));
      camera.x=x-(x-camera.x)*camera.scale/previous;camera.y=y-(y-camera.y)*camera.scale/previous;
      drawMap();
    },{passive:false});
    get('sim-fit').addEventListener('click',()=>{camera={scale:1,x:0,y:0};drawMap();});
    get('sim-pulses').addEventListener('change',drawMap);
    get('sim-map-peer').addEventListener('change',event=>{selectedPeer=event.target.value?Number(event.target.value):null;showMapPeer();});
  }
})();
