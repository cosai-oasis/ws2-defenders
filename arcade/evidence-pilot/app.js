'use strict';
const $ = id => document.getElementById(id);
const names = {red: 'Red', blue: 'Blue', harness: 'Harness'};
let invitation = '';
let currentInteraction;
let interactionSelection = 0;

async function api(path, body) {
  const response = await fetch('/api/' + path, body === undefined ? {} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function describe(record) {
  return `${record.case} · ${record.model} · ${record.conditions} internally consistent conditions · ${record.snapshot}`;
}

function showInteraction(view) {
  currentInteraction = view;
  $('interaction').hidden = false;
  $('download-interaction').hidden = !view;
  $('interaction-rows').replaceChildren();
  if (!view) return;
  $('interaction-status').textContent = view.case_id + ' · Recorded conditions';
  for (const item of view.interactions) {
    const detail = document.createElement('details');
    const title = document.createElement('summary');
    const body = document.createElement('pre');
    title.textContent = 'Round ' + item.round + ' · ' + item.condition;
    body.textContent = JSON.stringify(item, null, 2);
    detail.append(title, body);
    $('interaction-rows').append(detail);
  }
  $('interaction').scrollIntoView({block: 'start'});
}

async function inspectSubmission(id) {
  const selection = ++interactionSelection;
  showInteraction(null);
  $('interaction-status').textContent = 'Loading interaction details…';
  try {
    const view = await api('interaction?id=' + encodeURIComponent(id));
    if (selection === interactionSelection) showInteraction(view);
  } catch (error) {
    if (selection === interactionSelection) $('interaction-status').textContent = error.message;
  }
}

async function session() {
  try {
    const {roles} = await api('session');
    $('workspace').textContent = roles.map(role => names[role]).join(' / ') + ' workspace';
    $('status').textContent = 'Workspace active.';
    $('signout').hidden = false;
    $('saved').hidden = false;
    $('verify').hidden = !roles.includes('harness');
    const {submissions} = await api('submissions');
    $('submissions').replaceChildren();
    for (const item of submissions) {
      const row = document.createElement('li');
      row.textContent = `${item.id} · ${item.owner} · ${item.checked ? describe(item.checked) : 'Review required'}`;
      if (item.checked) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = 'View interaction';
        button.onclick = () => inspectSubmission(item.id);
        row.append(' ', button);
      }
      $('submissions').append(row);
    }
    if (!submissions.length) $('submissions').textContent = 'No saved submissions on this station.';
  } catch (error) {
    $('status').textContent = error.message;
  }
}

async function preview() {
  if (location.pathname !== '/join' || !location.hash) return session();
  const token = invitation = location.hash.slice(1);
  history.replaceState(null, '', '/join');
  $('activate').hidden = true;
  try {
    const {roles} = await api('invite-preview', JSON.stringify({token}));
    if (token !== invitation) return;
    $('status').textContent = 'Invitation for ' + roles.map(role => names[role]).join(' / ');
    $('activate').hidden = false;
  } catch (error) {
    if (token === invitation) $('status').textContent = error.message;
  }
}

$('activate').onclick = async () => {
  $('activate').disabled = true;
  try {
    await api('activate', JSON.stringify({token: invitation}));
    invitation = '';
    history.replaceState(null, '', '/');
    $('activate').hidden = true;
    await session();
  } catch (error) {
    $('status').textContent = error.message;
  } finally {
    $('activate').disabled = false;
  }
};

$('check').onclick = async () => {
  const file = $('record').files[0];
  $('check').disabled = true;
  const selection = ++interactionSelection;
  showInteraction(null);
  $('interaction-status').textContent = 'Checking comparison evidence…';
  $('result').textContent = 'Checking…';
  try {
    if (!file || file.size > 64 * 1024 * 1024) throw new Error('Choose a comparison JSON up to 64 MiB.');
    const result = await api('verify', await file.text());
    $('result').textContent = describe(result);
    if (selection === interactionSelection) showInteraction(result.interaction);
  } catch (error) {
    $('result').textContent = error.message;
    if (selection === interactionSelection) $('interaction-status').textContent = 'No interaction details for this file.';
  } finally {
    $('check').disabled = false;
  }
};

$('download-interaction').onclick = () => {
  if (!currentInteraction) return;
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(currentInteraction, null, 2)], {type: 'application/json'}));
  link.download = 'arcade-interaction-analysis.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};

$('signout').onclick = async () => {
  try {
    await api('signout', '{}');
    location.replace('/');
  } catch (error) {
    $('status').textContent = error.message;
  }
};

window.addEventListener('hashchange', preview);
preview();
