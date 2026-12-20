/* Diet Tracker PWA client logic — zero inline JS, strict CSP compatible */
(() => {
  const THEME_KEY = 'devsusana:dietTheme';
  const LABELS = { green: 'En objetivo', yellow: 'Cerca del límite', red: 'Límite superado' };
  const COLORS = { green: 'var(--status-green)', yellow: 'var(--status-yellow)', red: 'var(--status-red)' };
  let lastAnalysis = null;

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    $('theme-toggle').textContent = theme === 'dark' ? 'Modo claro' : 'Modo oscuro';
    localStorage.setItem(THEME_KEY, theme);
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme') || 'light';
    applyTheme(current === 'dark' ? 'light' : 'dark');
  }

  function showPinGate(message = '') {
    $('app-main').hidden = true;
    $('pin-gate').hidden = false;
    $('lock-btn').hidden = true;
    $('pin-error').textContent = message;
    $('pin-input').value = '';
    $('pin-input').focus();
  }

  function showAppMain(pinRequired) {
    $('pin-gate').hidden = true;
    $('app-main').hidden = false;
    $('lock-btn').hidden = !pinRequired;
    $('pin-error').textContent = '';
  }

  async function refresh() {
    const [sumRes, mealsRes] = await Promise.all([fetch('/api/v1/summary'), fetch('/api/v1/meals')]);
    if (sumRes.status === 401 || mealsRes.status === 401) {
      showPinGate('Sesión bloqueada. Introduce tu PIN.');
      return;
    }
    const sum = await sumRes.json();
    const meals = await mealsRes.json();

    const pill = $('daily-light');
    pill.className = `status-pill status-${sum.traffic_light}`;
    $('daily-light-text').textContent = LABELS[sum.traffic_light] || sum.traffic_light;

    $('metric-net-carbs').textContent = `${sum.total_net_carbs_g} / ${sum.daily_carb_limit_g} g`;
    $('metric-gl').textContent = `${sum.total_glycemic_load} / ${sum.daily_glycemic_load_limit}`;
    $('metric-remaining').textContent = `${sum.remaining_carbs_g} g`;

    const pct = Math.min(100, Math.max(0, (sum.total_net_carbs_g / sum.daily_carb_limit_g) * 100));
    const bar = $('carb-progress');
    bar.style.width = `${pct}%`;
    bar.style.backgroundColor = COLORS[sum.traffic_light] || COLORS.green;

    const list = $('meals-list');
    if (!meals.length) {
      list.innerHTML = '<p class="helper-text">Sin registros todavía.</p>';
      return;
    }

    list.innerHTML = meals.map((m) => `
      <div class="meal-item">
        <div>
          <div class="meal-name">${escapeHtml(m.name)}</div>
          <div class="meal-meta">${m.grams} g · Netos ${m.net_carbs_g} g · IG ${m.glycemic_index} · CG ${m.glycemic_load}</div>
        </div>
        <div class="meal-actions">
          <span class="status-pill status-${m.traffic_light}"><span class="status-dot"></span>${m.traffic_light}</span>
          <button type="button" class="btn btn-ghost delete-meal-btn" data-meal-id="${m.id}" aria-label="Eliminar">✕</button>
        </div>
      </div>
    `).join('');
  }

  function renderAnalysis(data) {
    lastAnalysis = data;
    $('analysis-result').hidden = false;

    const banner = $('spike-banner');
    banner.className = `alert-banner alert-${data.traffic_light}`;
    $('alert-message').textContent = data.alert_message;
    $('alert-advice').textContent = data.advice || '';

    $('analysis-dish').textContent = data.dish_name;
    const pill = $('analysis-pill');
    pill.className = `status-pill status-${data.traffic_light}`;
    pill.innerHTML = `<span class="status-dot"></span>IG ${data.glycemic_index} · CG ${data.glycemic_load}`;

    $('analysis-macros').textContent =
      `${data.grams} g · Carbs ${data.carbs_g} g (netos ${data.net_carbs_g} g) · Fibra ${data.fiber_g} g · Prot ${data.protein_g} g · ${data.calories} kcal`;

    $('analysis-ingredients').innerHTML = (data.ingredients || []).map((i) =>
      `<div class="ingredient-row"><span>${escapeHtml(i.name)} (${i.grams} g)</span><span class="meal-meta">Carbs ${i.carbs_g} g · IG ${i.glycemic_index}</span></div>`
    ).join('');
  }

  async function analyzeText() {
    const description = $('meal-description').value.trim();
    const status = $('ai-status');
    if (!description) return;
    status.textContent = 'Analizando nutrientes e impacto glucémico...';
    $('analyze-btn').disabled = true;
    try {
      const res = await fetch('/api/v1/meals/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description }),
      });
      const payload = await res.json();
      if (!res.ok) {
        status.textContent = payload.detail || 'No se pudo analizar la comida.';
        return;
      }
      status.textContent = '';
      renderAnalysis(payload);
    } finally {
      $('analyze-btn').disabled = false;
    }
  }

  async function analyzePhoto(event) {
    const file = event.target.files[0];
    if (!file) return;
    const status = $('ai-status');
    status.textContent = 'Analizando foto del plato con Gemini...';
    const formData = new FormData();
    formData.append('photo', file);
    formData.append('note', $('meal-description').value.trim());

    const res = await fetch('/api/v1/meals/analyze-photo', { method: 'POST', body: formData });
    const payload = await res.json();
    event.target.value = '';
    if (!res.ok) {
      status.textContent = payload.detail || 'No se pudo analizar la foto.';
      return;
    }
    status.textContent = '';
    renderAnalysis(payload);
  }

  async function saveAnalyzedMeal() {
    if (!lastAnalysis) return;
    await fetch('/api/v1/meals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: lastAnalysis.dish_name,
        grams: lastAnalysis.grams,
        carbs_g: lastAnalysis.carbs_g,
        fiber_g: lastAnalysis.fiber_g,
        protein_g: lastAnalysis.protein_g,
        fat_g: lastAnalysis.fat_g,
        calories: lastAnalysis.calories,
        glycemic_index: lastAnalysis.glycemic_index,
        source: lastAnalysis.source,
      }),
    });
    $('meal-description').value = '';
    $('analysis-result').hidden = true;
    lastAnalysis = null;
    refresh();
  }

  function editAnalyzedMeal() {
    if (!lastAnalysis) return;
    $('name').value = lastAnalysis.dish_name;
    $('grams').value = lastAnalysis.grams;
    $('carbs_g').value = lastAnalysis.carbs_g;
    $('fiber_g').value = lastAnalysis.fiber_g;
    $('glycemic_index').value = lastAnalysis.glycemic_index;
    const details = $('manual-details');
    details.open = true;
    details.scrollIntoView({ behavior: 'smooth' });
  }

  async function lookupBarcode() {
    const code = $('barcode').value.trim();
    const msg = $('barcode-msg');
    if (!code) return;
    msg.textContent = 'Consultando Open Food Facts...';
    const res = await fetch(`/api/v1/barcode/${encodeURIComponent(code)}`);
    if (!res.ok) {
      msg.textContent = 'Producto no encontrado.';
      return;
    }
    const p = await res.json();
    $('name').value = p.product_name;
    $('grams').value = 100;
    $('carbs_g').value = p.carbs_per_100g;
    $('fiber_g').value = p.fiber_per_100g;
    msg.textContent = `Cargado (por 100 g): ${p.product_name}`;
  }

  async function handleManualSubmit(event) {
    event.preventDefault();
    await fetch('/api/v1/meals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: $('name').value,
        grams: parseFloat($('grams').value),
        carbs_g: parseFloat($('carbs_g').value),
        fiber_g: parseFloat($('fiber_g').value || 0),
        glycemic_index: parseFloat($('glycemic_index').value || 50),
      }),
    });
    event.target.reset();
    $('grams').value = 100;
    $('fiber_g').value = 0;
    $('glycemic_index').value = 50;
    refresh();
  }

  async function handlePinSubmit(event) {
    event.preventDefault();
    const pin = $('pin-input').value.trim();
    const err = $('pin-error');
    const btn = $('pin-submit');
    if (!pin) return;
    err.textContent = '';
    btn.disabled = true;
    try {
      const res = await fetch('/api/v1/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        err.textContent = data.detail || 'PIN incorrecto.';
        return;
      }
      showAppMain(true);
      await refresh();
    } finally {
      btn.disabled = false;
    }
  }

  async function handleLock() {
    await fetch('/api/v1/auth/logout', { method: 'POST' });
    showPinGate('');
  }

  async function init() {
    applyTheme(localStorage.getItem(THEME_KEY) || 'light');

    $('theme-toggle').addEventListener('click', toggleTheme);
    $('lock-btn').addEventListener('click', handleLock);
    $('pin-form').addEventListener('submit', handlePinSubmit);
    $('analyze-btn').addEventListener('click', analyzeText);
    $('photo-input').addEventListener('change', analyzePhoto);
    $('save-analyzed-btn').addEventListener('click', saveAnalyzedMeal);
    $('edit-analyzed-btn').addEventListener('click', editAnalyzedMeal);
    $('barcode-btn').addEventListener('click', lookupBarcode);
    $('meal-form').addEventListener('submit', handleManualSubmit);

    $('meals-list').addEventListener('click', async (event) => {
      const btn = event.target.closest('.delete-meal-btn');
      if (!btn) return;
      await fetch(`/api/v1/meals/${btn.dataset.mealId}`, { method: 'DELETE' });
      refresh();
    });

    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }

    const authRes = await fetch('/api/v1/auth/status');
    const auth = await authRes.json();
    if (auth.pin_required && !auth.authenticated) {
      showPinGate('');
      return;
    }
    showAppMain(auth.pin_required);
    refresh();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
