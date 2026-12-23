/* Diet Tracker PWA client logic — zero inline JS, strict CSP compatible */
(() => {
  const THEME_KEY = 'devsusana:dietTheme';
  const GLYCEMIC_LABELS = { green: 'Glucemia OK', yellow: 'Cerca del límite', red: 'Límite superado' };
  const CALORIE_LABELS = { green: 'Calorías OK', yellow: 'Cerca del límite', red: 'Calorías superadas' };
  const MEAL_LABELS = { green: 'Bajo impacto', yellow: 'Impacto medio', red: 'Riesgo pico' };
  const PROFILE_LABELS = {
    diabetes: 'Diabetes',
    prediabetes: 'Prediabetes',
    weight_loss: 'Pérdida de peso',
    general: 'Nutrición y macros',
  };
  const COLORS = { green: 'var(--status-green)', yellow: 'var(--status-yellow)', red: 'var(--status-red)' };
  let lastAnalysis = null;
  let baseAnalysisIngredients = [];
  let currentMealCarbLimit = 40;
  let currentUsername = '';

  const $ = (id) => document.getElementById(id);

  function formatIngredientMeta(i) {
    const parts = [];
    if ((i.calories || 0) > 0) parts.push(`${Math.round(i.calories)} kcal`);
    parts.push(`Carbs ${i.carbs_g} g`);
    if ((i.fiber_g || 0) > 0) parts.push(`Fibra ${i.fiber_g} g`);
    if ((i.protein_g || 0) > 0) parts.push(`Prot ${i.protein_g} g`);
    if ((i.fat_g || 0) > 0) parts.push(`Grasas ${i.fat_g} g`);
    parts.push(`IG ${i.glycemic_index}`);
    return parts.join(' · ');
  }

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

  let currentAuthRequired = false;

  function setAuthTab(mode) {
    const isRegister = mode === 'register';
    $('login-form').hidden = isRegister;
    $('register-form').hidden = !isRegister;
    $('tab-login').classList.toggle('auth-tab-active', !isRegister);
    $('tab-register').classList.toggle('auth-tab-active', isRegister);
    $('login-error').textContent = '';
    $('register-error').textContent = '';
  }

  function showPinGate(message = '', preferRegister = false) {
    $('app-main').hidden = true;
    $('pin-gate').hidden = false;
    $('logout-btn').hidden = true;
    $('goals-shortcut-btn').hidden = true;
    $('brand-sub').textContent = 'Control diario · Nutrición y glucemia';
    setAuthTab(preferRegister ? 'register' : 'login');
    if (message) {
      $(preferRegister ? 'register-error' : 'login-error').textContent = message;
    }
  }

  function updateBrandSubtitle(username, healthProfile) {
    const profileLabel = PROFILE_LABELS[healthProfile] || 'Nutrición y glucemia';
    $('brand-sub').textContent = username && username !== 'local'
      ? `@${username} · ${profileLabel}`
      : `Control diario · ${profileLabel}`;
  }

  function showAppMain(username, authRequired, healthProfile = 'prediabetes') {
    currentAuthRequired = Boolean(authRequired);
    currentUsername = username || '';
    $('pin-gate').hidden = true;
    $('app-main').hidden = false;
    $('goals-shortcut-btn').hidden = false;
    $('logout-btn').hidden = !currentAuthRequired;
    updateBrandSubtitle(currentUsername, healthProfile);
  }

  function openGoalsPanel(welcomeMsg = '') {
    const details = $('goals-details');
    details.open = true;
    if (welcomeMsg) {
      $('goals-ai-status').textContent = welcomeMsg;
    }
    details.scrollIntoView({ behavior: 'smooth' });
  }

  function populateGoalsForm(goals) {
    if (goals.health_profile) {
      $('goal-health-profile').value = goals.health_profile;
    }
    if (typeof goals.meal_carb_limit_g === 'number') {
      currentMealCarbLimit = goals.meal_carb_limit_g;
    }
    $('goal-calories').value = Math.round(goals.daily_calorie_limit);
    $('goal-protein').value = goals.daily_protein_goal_g;
    $('goal-fat').value = goals.daily_fat_limit_g;
    $('goal-fiber').value = goals.daily_fiber_goal_g;
    $('goal-carbs').value = goals.daily_carb_limit_g;
    $('goal-gl').value = goals.daily_glycemic_load_limit;
    $('goal-meal-carbs').value = goals.meal_carb_limit_g;
  }

  async function loadUserGoals() {
    const res = await fetch('/api/v1/profile/goals');
    if (!res.ok) return;
    const profile = await res.json();
    if (profile.goals) {
      populateGoalsForm(profile.goals);
      updateBrandSubtitle(profile.username || currentUsername, profile.goals.health_profile);
    }
  }

  function todayIso() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const d = String(now.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }

  function selectedDate() {
    return $('target-date').value || todayIso();
  }

  function shiftIsoDate(isoDate, deltaDays) {
    const [y, m, d] = isoDate.split('-').map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d + deltaDays));
    const yy = dt.getUTCFullYear();
    const mm = String(dt.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(dt.getUTCDate()).padStart(2, '0');
    return `${yy}-${mm}-${dd}`;
  }

  function updateExportRangeVisibility() {
    const isCustom = $('export-range').value === 'custom';
    $('export-custom-dates').hidden = !isCustom;
    if (isCustom) {
      const end = selectedDate();
      if (!$('export-end-date').value) $('export-end-date').value = end;
      if (!$('export-start-date').value) $('export-start-date').value = shiftIsoDate(end, -6);
    }
  }

  function resolveExportDates() {
    const mode = $('export-range').value;
    const anchor = selectedDate();
    if (mode === 'day') return { start: anchor, end: anchor };
    if (mode === '7d') return { start: shiftIsoDate(anchor, -6), end: anchor };
    if (mode === '14d') return { start: shiftIsoDate(anchor, -13), end: anchor };
    if (mode === '30d') return { start: shiftIsoDate(anchor, -29), end: anchor };
    return {
      start: $('export-start-date').value || shiftIsoDate(anchor, -6),
      end: $('export-end-date').value || anchor,
    };
  }

  async function handleExportPdf() {
    const status = $('export-status');
    const btn = $('export-pdf-btn');
    const { start, end } = resolveExportDates();
    if (start > end) {
      status.textContent = 'La fecha "Desde" no puede ser posterior a "Hasta".';
      return;
    }

    btn.disabled = true;
    status.textContent = 'Generando informe PDF...';
    try {
      const url = `/api/v1/reports/pdf?start_date=${encodeURIComponent(start)}&end_date=${encodeURIComponent(end)}`;
      const res = await fetch(url);
      if (res.status === 401) {
        showPinGate('Introduce tu PIN para descargar tu informe.');
        return;
      }
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        status.textContent = err.detail || 'No se pudo generar el PDF.';
        return;
      }
      const blob = await res.blob();
      const disposition = res.headers.get('Content-Disposition') || '';
      const match = disposition.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : `dieta-${start}_a_${end}.pdf`;

      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = objectUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 2000);

      status.textContent = `PDF descargado (${start === end ? start : `${start} a ${end}`}).`;
    } catch (_err) {
      status.textContent = 'Error de conexión al generar el PDF.';
    } finally {
      btn.disabled = false;
    }
  }

  async function refresh() {
    const target = encodeURIComponent(selectedDate());
    const [sumRes, mealsRes] = await Promise.all([
      fetch(`/api/v1/summary?target_date=${target}`),
      fetch(`/api/v1/meals?target_date=${target}`),
    ]);
    if (sumRes.status === 401 || mealsRes.status === 401) {
      showPinGate('Introduce tu PIN para acceder.');
      return;
    }
    if (!sumRes.ok || !mealsRes.ok) {
      return;
    }
    const sum = await sumRes.json();
    const meals = await mealsRes.json();

    const pill = $('daily-light');
    pill.className = `status-pill status-${sum.traffic_light}`;
    $('daily-light-text').textContent = GLYCEMIC_LABELS[sum.traffic_light] || sum.traffic_light;

    $('metric-net-carbs').textContent = `${sum.total_net_carbs_g} / ${sum.daily_carb_limit_g} g`;
    $('metric-gl').textContent = `${sum.total_glycemic_load} / ${sum.daily_glycemic_load_limit}`;
    $('metric-remaining').textContent = `${sum.remaining_carbs_g} g`;

    const pct = Math.min(100, Math.max(0, (sum.total_net_carbs_g / sum.daily_carb_limit_g) * 100));
    const bar = $('carb-progress');
    bar.style.width = `${pct}%`;
    bar.style.backgroundColor = COLORS[sum.traffic_light] || COLORS.green;

    const calLight = sum.calorie_traffic_light || 'green';
    const calPill = $('cal-light');
    calPill.className = `status-pill status-${calLight}`;
    $('cal-light-text').textContent = CALORIE_LABELS[calLight] || calLight;

    $('metric-calories').textContent = `${Math.round(sum.total_calories)} / ${Math.round(sum.daily_calorie_limit)}`;
    const calRem = Math.round(sum.remaining_calories);
    $('metric-cal-remaining').textContent =
      calRem >= 0 ? `kcal · quedan ${calRem}` : `kcal · +${Math.abs(calRem)} sobre límite`;
    $('metric-protein').textContent = `${sum.total_protein_g} / ${sum.daily_protein_goal_g} g`;
    $('metric-fat').textContent = `${sum.total_fat_g} / ${sum.daily_fat_limit_g} g`;
    $('metric-fiber').textContent = `${sum.total_fiber_g} / ${sum.daily_fiber_goal_g} g`;

    const calPct = Math.min(100, Math.max(0, (sum.total_calories / sum.daily_calorie_limit) * 100));
    const calBar = $('cal-progress');
    calBar.style.width = `${calPct}%`;
    calBar.style.backgroundColor =
      calRem < 0 ? COLORS.red : calPct >= 75 ? COLORS.yellow : 'var(--accent)';

    const list = $('meals-list');
    if (!meals.length) {
      list.innerHTML = '<p class="helper-text">Sin registros en esta fecha.</p>';
      return;
    }

    list.innerHTML = meals.map((m) => {
      const mealLabel = MEAL_LABELS[m.traffic_light] || m.traffic_light;
      const hasIngredients = (m.ingredients || []).length > 0;
      const ingredientsHtml = hasIngredients
        ? `<div class="ingredients-list" data-saved-meal-id="${m.id}">
            <p class="ing-hint">Ajusta los gramos si algún peso estimado no coincide y guarda:</p>
            ${m.ingredients.map((i, idx) => `
              <div class="ingredient-row">
                <div class="ing-edit-wrap">
                  <span>${escapeHtml(i.name)}</span>
                  <input type="number" inputmode="decimal" class="ing-grams-input saved-ing-input" data-meal-id="${m.id}" data-ing-idx="${idx}" value="${i.grams}" min="0" max="5000" step="1" aria-label="Gramos de ${escapeHtml(i.name)}" />
                  <span class="meal-meta">g</span>
                </div>
                <span class="meal-meta">${formatIngredientMeta(i)}</span>
              </div>
            `).join('')}
            <div class="saved-weight-actions">
              <button type="button" class="btn btn-secondary save-weights-btn" data-meal-id="${m.id}" data-mode="ingredients">Guardar pesos</button>
              <span class="helper-text m-0" data-weight-status="${m.id}"></span>
            </div>
          </div>`
        : `<div class="ingredients-list" data-saved-meal-id="${m.id}">
            <div class="ingredient-row">
              <div class="ing-edit-wrap">
                <span>Peso total del plato</span>
                <input type="number" inputmode="decimal" class="ing-grams-input saved-total-input" data-meal-id="${m.id}" value="${m.grams}" min="1" max="5000" step="1" aria-label="Peso total en gramos" />
                <span class="meal-meta">g</span>
              </div>
              <button type="button" class="btn btn-secondary save-weights-btn" data-meal-id="${m.id}" data-mode="total">Guardar peso</button>
            </div>
            <span class="helper-text m-0" data-weight-status="${m.id}"></span>
          </div>`;
      const adviceHtml = m.advice ? `<div class="alert-advice">${escapeHtml(m.advice)}</div>` : '';
      return `
        <details class="meal-item">
          <summary class="meal-summary">
            <div>
              <div class="meal-name">${escapeHtml(m.name)}</div>
              <div class="meal-meta">${m.grams} g · ${Math.round(m.calories)} kcal · Netos ${m.net_carbs_g} g · IG ${m.glycemic_index} · CG ${m.glycemic_load}</div>
              <div class="meal-tap-hint">Pulsa para ver el detalle o ajustar pesos</div>
            </div>
            <div class="meal-actions">
              <span class="status-pill status-${m.traffic_light}"><span class="status-dot"></span>${escapeHtml(mealLabel)}</span>
              <button type="button" class="btn btn-ghost delete-meal-btn" data-meal-id="${m.id}" aria-label="Eliminar">✕</button>
            </div>
          </summary>
          <div class="meal-detail">
            <div class="alert-banner alert-${m.traffic_light}">
              <div class="alert-title">${escapeHtml(m.alert_message || mealLabel)}</div>
              ${adviceHtml}
            </div>
            <div class="meal-meta">
              Carbs totales ${m.carbs_g} g (netos ${m.net_carbs_g} g) · Fibra ${m.fiber_g} g · Prot ${m.protein_g} g · Grasas ${m.fat_g} g · ${Math.round(m.calories)} kcal
            </div>
            ${ingredientsHtml}
          </div>
        </details>
      `;
    }).join('');
  }

  function round1(val) {
    return Math.round(val * 10) / 10;
  }

  function updateAnalysisSummaryUi() {
    if (!lastAnalysis) return;
    const data = lastAnalysis;
    const banner = $('spike-banner');
    banner.className = `alert-banner alert-${data.traffic_light}`;
    $('alert-message').textContent = data.alert_message;
    $('alert-advice').textContent = data.advice || '';

    $('analysis-dish').textContent = data.dish_name;
    const pill = $('analysis-pill');
    pill.className = `status-pill status-${data.traffic_light}`;
    pill.innerHTML = `<span class="status-dot"></span>IG ${data.glycemic_index} · CG ${data.glycemic_load}`;

    $('analysis-macros').textContent =
      `${data.grams} g · ${Math.round(data.calories)} kcal · Carbs ${data.carbs_g} g (netos ${data.net_carbs_g} g) · Fibra ${data.fiber_g} g · Prot ${data.protein_g} g · Grasas ${data.fat_g} g`;
  }

  function recalculateFromIngredientGrams(idx, newGrams) {
    if (!lastAnalysis || !baseAnalysisIngredients[idx]) return;
    const base = baseAnalysisIngredients[idx];
    const safeGrams = Math.max(0, Math.min(5000, Number.isFinite(newGrams) ? newGrams : 0));
    const ratio = base.grams > 0 ? safeGrams / base.grams : 0;

    const updated = {
      ...base,
      grams: round1(safeGrams),
      carbs_g: round1(base.carbs_g * ratio),
      fiber_g: round1(base.fiber_g * ratio),
      protein_g: round1((base.protein_g || 0) * ratio),
      fat_g: round1((base.fat_g || 0) * ratio),
      calories: round1((base.calories || 0) * ratio),
    };
    lastAnalysis.ingredients[idx] = updated;

    const rowMeta = $('analysis-ingredients').querySelector(`[data-ing-meta="${idx}"]`);
    if (rowMeta) {
      rowMeta.textContent = formatIngredientMeta(updated);
    }

    const ings = lastAnalysis.ingredients;
    const sumGrams = round1(ings.reduce((acc, i) => acc + i.grams, 0));
    const sumCarbs = round1(ings.reduce((acc, i) => acc + i.carbs_g, 0));
    const sumFiber = round1(ings.reduce((acc, i) => acc + i.fiber_g, 0));
    const hasMacroDetail = ings.some((i) => (i.calories || 0) > 0 || (i.protein_g || 0) > 0 || (i.fat_g || 0) > 0);
    if (hasMacroDetail) {
      lastAnalysis.protein_g = round1(ings.reduce((acc, i) => acc + (i.protein_g || 0), 0));
      lastAnalysis.fat_g = round1(ings.reduce((acc, i) => acc + (i.fat_g || 0), 0));
      lastAnalysis.calories = round1(ings.reduce((acc, i) => acc + (i.calories || 0), 0));
    }
    lastAnalysis.grams = Math.max(1, sumGrams);
    lastAnalysis.carbs_g = sumCarbs;
    lastAnalysis.fiber_g = sumFiber;
    lastAnalysis.net_carbs_g = round1(Math.max(0, sumCarbs - sumFiber));

    const totalNet = ings.reduce((acc, i) => acc + Math.max(0, i.carbs_g - i.fiber_g), 0);
    lastAnalysis.glycemic_index = totalNet > 0
      ? round1(ings.reduce((acc, i) => acc + Math.max(0, i.carbs_g - i.fiber_g) * i.glycemic_index, 0) / totalNet)
      : 0;
    lastAnalysis.glycemic_load = round1((lastAnalysis.net_carbs_g * lastAnalysis.glycemic_index) / 100);

    if (lastAnalysis.glycemic_load >= 20 || lastAnalysis.net_carbs_g > currentMealCarbLimit || (lastAnalysis.glycemic_index >= 70 && lastAnalysis.net_carbs_g >= 15)) {
      lastAnalysis.traffic_light = 'red';
      lastAnalysis.alert_message = `Riesgo alto de pico (netos ${lastAnalysis.net_carbs_g} g, IG ${lastAnalysis.glycemic_index}, CG ${lastAnalysis.glycemic_load}).`;
    } else if (lastAnalysis.glycemic_load >= 11 || lastAnalysis.net_carbs_g >= currentMealCarbLimit * 0.7) {
      lastAnalysis.traffic_light = 'yellow';
      lastAnalysis.alert_message = `Impacto glucémico moderado (netos ${lastAnalysis.net_carbs_g} g, IG ${lastAnalysis.glycemic_index}, CG ${lastAnalysis.glycemic_load}).`;
    } else {
      lastAnalysis.traffic_light = 'green';
      lastAnalysis.alert_message = `Buena elección: impacto glucémico bajo (netos ${lastAnalysis.net_carbs_g} g, IG ${lastAnalysis.glycemic_index}, CG ${lastAnalysis.glycemic_load}).`;
    }

    updateAnalysisSummaryUi();
  }

  function renderAnalysis(data) {
    lastAnalysis = {
      ...data,
      ingredients: (data.ingredients || []).map((i) => ({ ...i })),
    };
    baseAnalysisIngredients = (data.ingredients || []).map((i) => ({ ...i }));
    $('analysis-result').hidden = false;
    updateAnalysisSummaryUi();

    const ings = lastAnalysis.ingredients;
    if (!ings.length) {
      $('analysis-ingredients').innerHTML = '';
      return;
    }
    const hint = '<p class="ing-hint">Esto es lo que estimó Gemini. Cambia el peso (g) de cualquier ingrediente para recalcular todo:</p>';
    $('analysis-ingredients').innerHTML = hint + ings.map((i, idx) => `
        <div class="ingredient-row">
          <div class="ing-edit-wrap">
            <span>${escapeHtml(i.name)}</span>
            <input type="number" inputmode="decimal" class="ing-grams-input" data-ing-idx="${idx}" value="${i.grams}" min="0" max="5000" step="1" aria-label="Gramos de ${escapeHtml(i.name)}" />
            <span class="meal-meta">g</span>
          </div>
          <span class="meal-meta" data-ing-meta="${idx}">${formatIngredientMeta(i)}</span>
        </div>
      `).join('');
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
        eaten_date: selectedDate(),
        alert_message: lastAnalysis.alert_message || '',
        advice: lastAnalysis.advice || '',
        ingredients: lastAnalysis.ingredients || [],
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
    $('calories').value = lastAnalysis.calories;
    $('protein_g').value = lastAnalysis.protein_g;
    $('fat_g').value = lastAnalysis.fat_g;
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
    $('calories').value = p.calories_per_100g;
    $('protein_g').value = p.protein_per_100g;
    $('fat_g').value = p.fat_per_100g;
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
        calories: parseFloat($('calories').value || 0),
        protein_g: parseFloat($('protein_g').value || 0),
        fat_g: parseFloat($('fat_g').value || 0),
        glycemic_index: parseFloat($('glycemic_index').value || 50),
        eaten_date: selectedDate(),
      }),
    });
    event.target.reset();
    $('grams').value = 100;
    $('fiber_g').value = 0;
    $('calories').value = 0;
    $('protein_g').value = 0;
    $('fat_g').value = 0;
    $('glycemic_index').value = 50;
    refresh();
  }

  async function handleLoginSubmit(event) {
    event.preventDefault();
    const username = $('login-username').value.trim();
    const pin = $('login-pin').value.trim();
    const err = $('login-error');
    const btn = $('login-submit');
    if (!username || !pin) return;
    err.textContent = '';
    btn.disabled = true;
    try {
      const res = await fetch('/api/v1/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, pin }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        err.textContent = data.detail || 'Usuario o PIN incorrectos.';
        return;
      }
      $('login-pin').value = '';
      showAppMain(data.username, true, data.goals ? data.goals.health_profile : 'prediabetes');
      if (data.goals) populateGoalsForm(data.goals);
      await refresh();
    } finally {
      btn.disabled = false;
    }
  }

  async function handleRegisterSubmit(event) {
    event.preventDefault();
    const username = $('reg-username').value.trim();
    const pin = $('reg-pin').value.trim();
    const invite_code = $('reg-invite').value.trim();
    const err = $('register-error');
    const btn = $('register-submit');
    if (!username || !pin) return;
    err.textContent = '';
    btn.disabled = true;
    try {
      const res = await fetch('/api/v1/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, pin, invite_code }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        err.textContent = data.detail || 'No se pudo crear la cuenta.';
        return;
      }
      $('reg-pin').value = '';
      $('reg-invite').value = '';
      showAppMain(data.username, true, data.goals ? data.goals.health_profile : 'prediabetes');
      if (data.goals) populateGoalsForm(data.goals);
      await refresh();
      openGoalsPanel('¡Cuenta creada! Elige tu perfil (diabetes, prediabetes...) y calcula tus objetivos con Gemini o ajústalos a mano.');
    } finally {
      btn.disabled = false;
    }
  }

  async function handleLogout() {
    await fetch('/api/v1/auth/logout', { method: 'POST' });
    showPinGate('', false);
  }

  async function handleSuggestGoals() {
    const profile_description = $('goals-profile-input').value.trim();
    const status = $('goals-ai-status');
    const btn = $('suggest-goals-btn');
    if (!profile_description) return;
    status.textContent = 'Calculando objetivos personalizados con Gemini...';
    btn.disabled = true;
    try {
      const res = await fetch('/api/v1/profile/suggest-goals', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ profile_description }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        status.textContent = data.detail || 'No se pudieron calcular objetivos.';
        return;
      }
      status.textContent = 'Objetivos propuestos rellenados abajo. Revisa y pulsa Guardar.';
      $('goals-ai-explanation').textContent = data.explanation || '';
      $('goals-ai-banner').hidden = !data.explanation;
      if (data.goals) populateGoalsForm(data.goals);
    } finally {
      btn.disabled = false;
    }
  }

  async function handleSaveGoals(event) {
    event.preventDefault();
    const msg = $('goals-save-msg');
    const btn = $('goals-save-btn');
    msg.textContent = '';
    btn.disabled = true;
    try {
      const res = await fetch('/api/v1/profile/goals', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          health_profile: $('goal-health-profile').value,
          daily_calorie_limit: parseFloat($('goal-calories').value),
          daily_protein_goal_g: parseFloat($('goal-protein').value),
          daily_fat_limit_g: parseFloat($('goal-fat').value),
          daily_fiber_goal_g: parseFloat($('goal-fiber').value),
          daily_carb_limit_g: parseFloat($('goal-carbs').value),
          daily_glycemic_load_limit: parseFloat($('goal-gl').value),
          meal_carb_limit_g: parseFloat($('goal-meal-carbs').value),
        }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        msg.textContent = data.detail || 'Error al guardar objetivos.';
        return;
      }
      const updated = await res.json();
      if (updated.goals) {
        updateBrandSubtitle(updated.username || currentUsername, updated.goals.health_profile);
      }
      msg.textContent = 'Perfil y objetivos guardados y aplicados a tu panel.';
      await refresh();
    } finally {
      btn.disabled = false;
    }
  }

  async function init() {
    applyTheme(localStorage.getItem(THEME_KEY) || 'light');
    $('target-date').value = todayIso();

    $('theme-toggle').addEventListener('click', toggleTheme);
    $('goals-shortcut-btn').addEventListener('click', () => openGoalsPanel(''));
    $('logout-btn').addEventListener('click', handleLogout);
    $('tab-login').addEventListener('click', () => setAuthTab('login'));
    $('tab-register').addEventListener('click', () => setAuthTab('register'));
    $('login-form').addEventListener('submit', handleLoginSubmit);
    $('register-form').addEventListener('submit', handleRegisterSubmit);
    $('suggest-goals-btn').addEventListener('click', handleSuggestGoals);
    $('goals-form').addEventListener('submit', handleSaveGoals);
    $('target-date').addEventListener('change', refresh);
    $('export-range').addEventListener('change', updateExportRangeVisibility);
    $('export-pdf-btn').addEventListener('click', handleExportPdf);
    $('analyze-btn').addEventListener('click', analyzeText);
    $('photo-input').addEventListener('change', analyzePhoto);
    $('save-analyzed-btn').addEventListener('click', saveAnalyzedMeal);
    $('edit-analyzed-btn').addEventListener('click', editAnalyzedMeal);
    $('analysis-ingredients').addEventListener('input', (event) => {
      const input = event.target.closest('.ing-grams-input');
      if (!input) return;
      recalculateFromIngredientGrams(Number(input.dataset.ingIdx), parseFloat(input.value));
    });
    $('barcode-btn').addEventListener('click', lookupBarcode);
    $('meal-form').addEventListener('submit', handleManualSubmit);

    $('meals-list').addEventListener('click', async (event) => {
      const delBtn = event.target.closest('.delete-meal-btn');
      if (delBtn) {
        event.preventDefault();
        event.stopPropagation();
        await fetch(`/api/v1/meals/${delBtn.dataset.mealId}`, { method: 'DELETE' });
        refresh();
        return;
      }

      const saveBtn = event.target.closest('.save-weights-btn');
      if (!saveBtn) return;
      event.preventDefault();
      event.stopPropagation();
      const mealId = saveBtn.dataset.mealId;
      const mode = saveBtn.dataset.mode;
      const container = $('meals-list').querySelector(`[data-saved-meal-id="${mealId}"]`);
      const statusEl = container ? container.querySelector(`[data-weight-status="${mealId}"]`) : null;
      if (!container) return;

      let body = {};
      if (mode === 'ingredients') {
        const inputs = Array.from(container.querySelectorAll('.saved-ing-input'));
        body = { ingredient_grams: inputs.map((el) => Math.max(0, parseFloat(el.value) || 0)) };
      } else {
        const totalInput = container.querySelector('.saved-total-input');
        body = { grams: Math.max(1, parseFloat(totalInput ? totalInput.value : '1') || 1) };
      }

      saveBtn.disabled = true;
      if (statusEl) statusEl.textContent = 'Recalculando...';
      try {
        const res = await fetch(`/api/v1/meals/${mealId}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          if (statusEl) statusEl.textContent = err.detail || 'No se pudo actualizar.';
          return;
        }
        await refresh();
      } finally {
        saveBtn.disabled = false;
      }
    });

    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }

    const authRes = await fetch('/api/v1/auth/status');
    const auth = await authRes.json();
    if (auth.auth_required && !auth.authenticated) {
      const firstSetup = !auth.has_users;
      if (firstSetup) {
        $('register-hint').textContent =
          'Crea tu primera cuenta con tu código de invitación para heredar tus comidas anteriores.';
      }
      showPinGate('', firstSetup);
      return;
    }
    showAppMain(auth.username, auth.auth_required, auth.health_profile || 'prediabetes');
    await loadUserGoals();
    refresh();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
