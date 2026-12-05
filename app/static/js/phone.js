/*
 * Rangoli Boutique on a phone. The page first asks what the shopper would
 * like to see, then shows those designs as cards to swipe through, or as a
 * grid. Without JavaScript, or on a wider screen, the normal page shows.
 *
 * The address keeps the place (?see=kurtis&view=cards&i=2), so the phone's
 * back button, a reload and a shared link all land where the shopper was.
 * A kind's own page (/kurtis, D.start) opens straight on that kind's cards.
 */
(function () {
  'use strict';

  var source = document.getElementById('phone-data');
  if (!source || !window.matchMedia('(max-width: 767px)').matches) return;
  if (sessionStorage.getItem('ph-off') === '1') return; // asked for the full page
  var D;
  try { D = JSON.parse(source.textContent); } catch (e) { return; }
  if (!D.items || !D.items.length) return; // nothing on sale: the normal page says so

  var ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(v) { return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) { return ESC[c]; }); }
  function pieces(n) { return n + (n === 1 ? ' piece' : ' pieces'); }

  var ALL = { key: 'all', label: 'Everything', count: D.items.length };
  var PAGE_TITLE = document.title; // written for search engines: keep it where it fits
  // On /kurtis the kind needs no ?see= (a shopper who goes back to the choices is on / instead).
  function startKind() { return D.start && location.pathname === '/' + D.start ? D.start : null; }
  function kindOf(key) {
    if (key === 'all') return ALL;
    for (var i = 0; i < D.kinds.length; i++) if (D.kinds[i].key === key) return D.kinds[i];
    return null;
  }
  function itemsOf(key) {
    return key === 'all' ? D.items : D.items.filter(function (item) { return item.kind === key; });
  }

  var ICON = {
    back: '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg>',
    grid: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><rect x="4" y="4" width="6.5" height="6.5" rx="1"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1"/></svg>',
    cards: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><rect x="6" y="3.5" width="12" height="17" rx="1.5"/><path d="M3 6.5v11M21 6.5v11" stroke-linecap="round"/></svg>',
    next: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>',
    wa: '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12.05 2a9.88 9.88 0 00-8.43 15.02L2 22l5.12-1.62A9.88 9.88 0 1012.05 2zm5.74 13.95c-.24.68-1.42 1.3-1.96 1.38-.5.07-1.13.1-1.83-.12a16.7 16.7 0 01-1.66-.61c-2.92-1.26-4.83-4.2-4.97-4.4-.15-.19-1.19-1.58-1.19-3.01 0-1.44.75-2.14 1.02-2.43.27-.3.58-.37.78-.37h.56c.18 0 .42-.07.65.5.24.58.83 2 .9 2.15.07.14.12.31.02.5-.1.2-.15.32-.29.49l-.44.51c-.14.15-.3.31-.13.6.17.3.77 1.27 1.65 2.05 1.13 1.01 2.09 1.32 2.38 1.47.3.15.47.12.64-.07.17-.2.73-.85.92-1.15.2-.29.39-.24.66-.14.27.1 1.71.81 2 .96.3.14.49.22.56.34.07.12.07.7-.17 1.38z"/></svg>',
  };

  // ── the screen ────────────────────────────────────────────────────────
  var root = document.createElement('div');
  root.className = 'ph';
  document.body.appendChild(root);
  document.documentElement.classList.add('ph-on');

  function readState() {
    var q = new URLSearchParams(location.search);
    var key = q.get('see') || startKind();
    if (!key || !kindOf(key)) return { v: 'ask' };
    var index = parseInt(q.get('i') || '0', 10) || 0;
    return { v: q.get('view') === 'grid' ? 'grid' : 'cards', k: key, i: Math.max(0, index) };
  }
  function urlOf(st) {
    if (st.v === 'ask') return D.start ? '/' : location.pathname;
    var start = startKind();
    var q = new URLSearchParams();
    if (st.k !== start) q.set('see', st.k);
    if (st.k !== start || st.v !== 'cards') q.set('view', st.v);
    if (st.v === 'cards' && st.i) q.set('i', String(st.i));
    var query = q.toString();
    return location.pathname + (query ? '?' + query : '');
  }
  var current = readState();
  // Steps taken since the choices screen, so the back arrow can return there
  // the way the phone's own back button would.
  var depth = 0;
  var fromAsk = current.v === 'ask';
  var jumping = false;
  function go(st, replace) {
    current = st;
    if (!replace) depth++;
    history[replace ? 'replaceState' : 'pushState'](st, '', urlOf(st));
    render();
  }
  window.addEventListener('popstate', function () {
    if (jumping) jumping = false;
    else depth = Math.max(0, depth - 1);
    current = readState();
    render();
  });

  function photo(item, eager) {
    return item.img
      ? '<img src="' + esc(item.img) + '" alt="' + esc(item.title) + '"' + (eager ? '' : ' loading="lazy"') + ' decoding="async">'
      : '<span class="ph-nophoto">' + esc(item.id) + '</span>';
  }

  function askView() {
    var choices = D.kinds.map(function (k) {
      return '<li><button class="ph-choice" data-kind="' + esc(k.key) + '" data-track="pick" data-x="' + esc(k.key) + '">'
        + '<span class="ph-choice-img">' + (k.img ? '<img src="' + esc(k.img) + '" alt="" decoding="async">' : '') + '</span>'
        + '<span class="ph-choice-text"><span class="ph-choice-name">' + esc(k.label) + '</span>'
        + '<span class="ph-choice-count">' + pieces(k.count) + '</span></span>' + ICON.next + '</button></li>';
    }).join('');
    return '<div class="ph-ask">'
      + '<header class="ph-brand"><span class="ph-brand-name">Rangoli Boutique</span>'
      + '<span class="ph-brand-sub">Curated by Poonam Jain</span></header>'
      + '<h1 class="ph-q">What would you like to see?</h1>'
      + (D.kinds.length > 1 ? '<ul class="ph-choices">' + choices + '</ul>' : '')
      + '<button class="ph-all" data-kind="all" data-track="pick" data-x="all">Show me everything <span>' + pieces(D.items.length) + '</span></button>'
      + '<footer class="ph-foot">'
      + '<a href="' + esc(D.instagram) + '" target="_blank" rel="noopener" data-track="insta">Instagram</a>'
      + '<a href="' + esc(D.whatsapp) + '" target="_blank" rel="noopener" data-track="whatsapp">WhatsApp us</a>'
      + '<button class="ph-link" data-act="full">Full page</button>'
      + '</footer></div>';
  }

  function bar(kind, list, view) {
    var other = view === 'cards' ? 'grid' : 'cards';
    var chips = [ALL].concat(D.kinds).map(function (k) {
      return '<button class="ph-chip" data-kind="' + esc(k.key) + '"' + (k.key === kind.key ? ' aria-current="true"' : '') + '>'
        + esc(k.label) + '</button>';
    }).join('');
    return '<header class="ph-bar">'
      + '<button class="ph-icon" data-act="ask" aria-label="Back to the choices">' + ICON.back + '</button>'
      + '<div class="ph-bar-title"><strong>' + esc(kind.label) + '</strong>'
      + '<span class="ph-count" aria-live="polite">' + (view === 'cards' ? '' : pieces(list.length)) + '</span></div>'
      + '<button class="ph-icon" data-act="' + other + '"' + (other === 'grid' ? ' data-track="grid"' : '') + ' aria-label="' + (other === 'grid' ? 'Show as a grid' : 'Show one at a time') + '">'
      + ICON[other] + '</button></header>'
      + (D.kinds.length > 1 ? '<nav class="ph-chips" aria-label="Kinds">' + chips + '</nav>' : '');
  }

  function cardsView(kind, list) {
    var cards = list.map(function (item, n) {
      var sizes = item.sizes.length ? '<p class="ph-sizes">Sizes ' + item.sizes.map(esc).join(' · ') + '</p>' : '';
      return '<article class="ph-card" aria-roledescription="slide" aria-label="' + (n + 1) + ' of ' + list.length + '">'
        + '<a class="ph-photo" href="' + esc(item.url) + '">' + photo(item, Math.abs(n - current.i) < 2)
        + (item.new ? '<span class="ph-new">New</span>' : '') + '</a>'
        + '<div class="ph-info">'
        + '<div class="ph-line"><h2 class="ph-title">' + esc(item.title) + '</h2><span class="ph-id">' + esc(item.id) + '</span></div>'
        + '<p class="ph-price">' + esc(item.price) + (item.usd ? ' <span>~$' + esc(item.usd) + '</span>' : '') + '</p>'
        + sizes
        + '<div class="ph-actions"><a class="ph-wa" href="' + esc(item.wa) + '" target="_blank" rel="noopener" data-track="whatsapp" data-d="' + esc(item.id) + '">' + ICON.wa + 'Ask on WhatsApp</a>'
        + '<a class="ph-more" href="' + esc(item.url) + '">Details</a></div>'
        + '</div></article>';
    }).join('');
    var hint = list.length > 1 && sessionStorage.getItem('ph-swiped') !== '1'
      ? '<div class="ph-hint" aria-hidden="true">Swipe for more ' + ICON.next + '</div>' : '';
    return '<div class="ph-view">' + bar(kind, list, 'cards')
      + '<div class="ph-track" aria-roledescription="carousel" aria-label="' + esc(kind.label) + '">' + cards + '</div>'
      + hint + '</div>';
  }

  function gridView(kind, list) {
    var cells = list.map(function (item, n) {
      return '<li><button class="ph-cell" data-i="' + n + '">'
        + '<span class="ph-cell-img">' + photo(item, n < 6) + (item.new ? '<span class="ph-new">New</span>' : '') + '</span>'
        + '<span class="ph-cell-title">' + esc(item.title) + '</span>'
        + '<span class="ph-cell-price">' + esc(item.price) + '</span></button></li>';
    }).join('');
    return '<div class="ph-view">' + bar(kind, list, 'grid') + '<ul class="ph-grid">' + cells + '</ul></div>';
  }

  // ── swiping ───────────────────────────────────────────────────────────
  var saveTimer = 0;
  var cardsSeen = {}; // each design is reported once per page load
  function seeCard(item) {
    if (cardsSeen[item.id] || !window.rbTrack) return;
    cardsSeen[item.id] = true;
    window.rbTrack('card', item.id);
  }
  function watchTrack(list) {
    var track = root.querySelector('.ph-track');
    var count = root.querySelector('.ph-count');
    var hint = root.querySelector('.ph-hint');
    var cards = track.children;
    function indexNow() {
      var middle = track.scrollLeft + track.clientWidth / 2;
      var best = 0;
      for (var n = 0; n < cards.length; n++) {
        if (Math.abs(cards[n].offsetLeft + cards[n].offsetWidth / 2 - middle)
          < Math.abs(cards[best].offsetLeft + cards[best].offsetWidth / 2 - middle)) best = n;
      }
      return best;
    }
    function show(n) {
      count.textContent = (n + 1) + ' of ' + list.length;
      seeCard(list[n]);
      // load the photo either side before it slides in
      [n - 1, n + 1].forEach(function (m) {
        var img = cards[m] && cards[m].querySelector('img[loading="lazy"]');
        if (img) img.removeAttribute('loading');
      });
    }
    var start = Math.min(current.i, list.length - 1);
    var card = cards[start];
    track.scrollLeft = card.offsetLeft - (track.clientWidth - card.offsetWidth) / 2;
    show(start);
    var ticking = false;
    track.addEventListener('scroll', function () {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(function () {
        ticking = false;
        var n = indexNow();
        show(n);
        if (n !== start && hint) {
          hint.remove();
          hint = null;
          sessionStorage.setItem('ph-swiped', '1');
        }
        clearTimeout(saveTimer);
        saveTimer = setTimeout(function () {
          if (current.v === 'cards' && current.i !== n) {
            current = { v: 'cards', k: current.k, i: n };
            history.replaceState(current, '', urlOf(current));
          }
        }, 250);
      });
    }, { passive: true });
  }

  function render() {
    clearTimeout(saveTimer);
    var st = current;
    if (st.v === 'ask') {
      root.innerHTML = askView();
      document.title = D.start ? 'Rangoli Boutique' : PAGE_TITLE;
    } else {
      var kind = kindOf(st.k);
      var list = itemsOf(st.k);
      root.innerHTML = st.v === 'grid' ? gridView(kind, list) : cardsView(kind, list);
      document.title = st.k === startKind() ? PAGE_TITLE : kind.label + ' — Rangoli Boutique';
      if (st.v === 'cards') watchTrack(list);
      var chip = root.querySelector('.ph-chip[aria-current]');
      if (chip) chip.scrollIntoView({ inline: 'center', block: 'nearest' });
    }
    root.scrollTop = 0;
  }

  root.addEventListener('click', function (event) {
    var el = event.target.closest('button');
    if (!el) return;
    if (el.dataset.kind) {
      // From the choices a new step (back returns there); between kinds the same step.
      var view = current.v === 'ask' ? 'cards' : current.v;
      go({ v: view, k: el.dataset.kind, i: 0 }, current.v !== 'ask');
    } else if (el.dataset.i) {
      go({ v: 'cards', k: current.k, i: parseInt(el.dataset.i, 10) });
    } else if (el.dataset.act === 'ask') {
      if (fromAsk && depth > 0) {
        jumping = true;
        history.go(-depth);
        depth = 0;
      } else {
        // Opened straight on a kind (a shared link): the choices take its place.
        fromAsk = true;
        depth = 0;
        go({ v: 'ask' }, true);
      }
    } else if (el.dataset.act === 'grid' || el.dataset.act === 'cards') {
      go({ v: el.dataset.act, k: current.k, i: current.i || 0 });
    } else if (el.dataset.act === 'full') {
      sessionStorage.setItem('ph-off', '1');
      root.remove();
      document.documentElement.classList.remove('ph-on');
      history.replaceState(null, '', location.pathname);
    }
  });

  history.replaceState(current, '', urlOf(current));
  render();
})();
