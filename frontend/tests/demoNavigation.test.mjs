import test from 'node:test';
import assert from 'node:assert/strict';
import {
  clearInspectionOnScenarioChange,
  closeInspectionState,
  isInspectionVisible,
  openInspectionState,
  routerStatusLabel,
} from '../src/utils/demoNavigation.js';

test('opening router or link inspection switches to investigation, preserves returnView, and renders panel', () => {
  const fromOverview = { view: 'overview', returnView: 'overview', selectedLink: null, selectedRouter: null };
  const routerOpen = openInspectionState(fromOverview, { kind: 'router', id: 'R1' });
  assert.equal(routerOpen.view, 'investigation');
  assert.equal(routerOpen.returnView, 'overview');
  assert.equal(routerOpen.selectedRouter, 'R1');
  assert.equal(routerOpen.selectedLink, null);
  assert.equal(isInspectionVisible({ ...routerOpen, showAllSections: false }), true);

  // Opening a connection from Diagnostics remembers Diagnostics as returnView
  const fromDiagnostics = { view: 'diagnostics', returnView: 'diagnostics', selectedLink: null, selectedRouter: null };
  const linkOpen = openInspectionState(fromDiagnostics, { kind: 'link', id: 'R2-R4' });
  assert.equal(linkOpen.view, 'investigation');
  assert.equal(linkOpen.returnView, 'diagnostics');
  assert.equal(linkOpen.selectedLink, 'R2-R4');
  assert.equal(isInspectionVisible({ ...linkOpen, showAllSections: false }), true);

  // Clicking an adjacent link inside inspection preserves original returnView
  const adjacentOpen = openInspectionState(linkOpen, { kind: 'link', id: 'R1-R2' });
  assert.equal(adjacentOpen.returnView, 'diagnostics');
  assert.equal(adjacentOpen.selectedLink, 'R1-R2');
});

test('closing inspection or changing scenario clears selection and restores previous tab', () => {
  const openInDiagnostics = { view: 'investigation', returnView: 'diagnostics', selectedLink: 'R2-R4', selectedRouter: null };
  const closed = closeInspectionState(openInDiagnostics);
  assert.equal(closed.view, 'diagnostics');
  assert.equal(closed.selectedLink, null);
  assert.equal(closed.selectedRouter, null);
  assert.equal(isInspectionVisible({ ...closed, showAllSections: false }), false);

  const afterScenario = clearInspectionOnScenarioChange(openInDiagnostics);
  assert.equal(afterScenario.view, 'diagnostics');
  assert.equal(afterScenario.selectedLink, null);
});

test('routerStatusLabel accurately reflects collected observations without overstating health', () => {
  assert.equal(routerStatusLabel('healthy'), 'No fault findings');
  assert.equal(routerStatusLabel('fault'), 'Fault signals');
  assert.equal(routerStatusLabel('unknown'), 'Unknown');
});
