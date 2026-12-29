/* Shared entry point for components that can seed a research conversation.
 *
 * A handoff opens /chat?about={kind}&id={id}&build=…&from=…&breadcrumbs=…. Chat
 * fetches the canonical record for the kind and drafts an editable prompt; nothing
 * is sent until the user presses Send. Computed results that have no record URL
 * (enrichment) travel through this tab's sessionStorage under a one-time key.
 */
window.AmigoChat = (() => {
  const availability = window.amigoAuth.then(async auth => {
    if (!AmigoProfile.shows('nav', '/chat') || (auth.login_enabled && !auth.user)) return false;
    const response = await fetch('/api/chat/config', {cache: 'no-store'});
    return response.ok && (await response.json()).enabled;
  }).catch(() => false);
  const HANDOFF_PREFIX = 'amigo3-chat-handoff-';

  function breadcrumbs(last) {
    const back = document.querySelector('#back-results');
    return [back?.textContent.trim(), document.querySelector('h1')?.textContent.trim(), last].filter(Boolean);
  }

  function open(about, values, trail, from) {
    const params = new URLSearchParams({about, ...values,
      from: from || location.pathname + location.search + location.hash, breadcrumbs: JSON.stringify(breadcrumbs(trail))});
    location.href = '/chat?' + params;
  }

  // label: button text; handoff(): {about, values, trail}, called on click.
  function button(label, handoff, title) {
    const element = document.createElement('button');
    element.type = 'button'; element.className = 'text-button chat-about';
    element.textContent = label; element.hidden = true;
    if (title) element.title = title;
    availability.then(enabled => { element.hidden = !enabled; });
    element.onclick = () => { const h = handoff(); if (h) open(h.about, h.values, h.trail, h.from); };
    return element;
  }

  function annotationButton(record, buildId) {
    return button('Chat about this', () => ({about: 'annotation', values: {id: record.id, build: buildId}, trail: 'Annotation ' + record.id}),
      'Discuss this annotation, its cited evidence and any review assessment');
  }

  // A cited paper; gene narrows the discussion to how that gene's review uses it.
  function referenceButton(id, buildId, gene, label = 'Chat about this paper') {
    return button(label, () => ({about: 'reference', values: {id, build: buildId, ...(gene ? {gene} : {})}, trail: id}),
      'Read the cached abstract and discuss how annotations and reviews use this paper');
  }

  // An AI gene review, or one assessment in it (entry is a review entry ID).
  function reviewButton(geneId, buildId, entry, label) {
    return button(label || (entry ? 'Chat about this assessment' : 'Chat about this review'),
      () => ({about: 'review', values: {id: geneId, build: buildId, ...(entry ? {entry} : {})}, trail: entry ? 'Review entry ' + entry : 'Gene review'}),
      entry ? 'Question this review decision against its evidence' : 'Critically assess this AI gene review');
  }

  function reportButton(id, buildId) {
    return button('Chat about this report', () => ({about: 'report', values: {id, build: buildId}, trail: 'Report'}),
      'Discuss this research report and check its claims against the build');
  }

  // context(): {build_id, context, from?} computed on the page, or null; from is the result's own link.
  function resultButton(about, label, context, title) {
    return button(label, () => {
      const value = context();
      if (!value) return null;
      const key = crypto.randomUUID().replaceAll('-', '');
      try { sessionStorage.setItem(HANDOFF_PREFIX + key, JSON.stringify(value)); }
      catch { alert('This browser blocked session storage, so the results cannot be handed to chat.'); return null; }
      return {about, values: {handoff: key, build: value.build_id}, trail: label.replace(/^Chat about /, ''), from: value.from};
    }, title);
  }

  return {annotationButton, referenceButton, reviewButton, reportButton, resultButton, HANDOFF_PREFIX};
})();
