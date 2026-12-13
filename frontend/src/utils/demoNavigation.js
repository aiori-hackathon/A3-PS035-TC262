export function openInspectionState(state, { kind, id }) {
  const returnView = state.view === 'investigation' ? (state.returnView || 'overview') : state.view;
  return {
    ...state,
    view: 'investigation',
    returnView,
    selectedLink: kind === 'link' ? id : null,
    selectedRouter: kind === 'router' ? id : null,
  };
}

export function closeInspectionState(state) {
  const nextView = state.view === 'investigation' ? (state.returnView || 'overview') : state.view;
  return {
    ...state,
    view: nextView,
    selectedLink: null,
    selectedRouter: null,
  };
}

export function clearInspectionOnScenarioChange(state) {
  return closeInspectionState(state);
}

export function isInspectionVisible({ view, showAllSections, selectedLink, selectedRouter }) {
  return Boolean((selectedLink || selectedRouter) && (showAllSections || view === 'investigation'));
}

export function routerStatusLabel(status) {
  if (status === 'healthy') return 'No fault findings';
  if (status === 'fault') return 'Fault signals';
  return 'Unknown';
}
