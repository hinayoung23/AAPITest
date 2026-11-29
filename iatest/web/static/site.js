/* Native navigation, optional scroll effects. No route interception or form replay. */
(function () {
  'use strict';
  var root = document.documentElement;
  root.classList.add('site-interactive');
  var menu = document.querySelector('.site-menu-toggle');
  var navigation = document.querySelector('.site-nav');
  var preferences = document.querySelector('.site-preferences');
  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  var narrow = window.matchMedia('(max-width: 1240px)');
  function closeMenu() {
    document.body.classList.remove('nav-open');
    if (menu) menu.setAttribute('aria-expanded', 'false');
  }
  if (menu && navigation) {
    menu.addEventListener('click', function () {
      var open = document.body.classList.toggle('nav-open');
      menu.setAttribute('aria-expanded', String(open));
      if (open && preferences) preferences.open = false;
    });
    navigation.addEventListener('click', function (event) {
      if (event.target.closest('a')) closeMenu();
    });
    document.addEventListener('click', function (event) {
      if (!event.target.closest('.site-header')) {
        closeMenu();
        if (preferences) preferences.open = false;
      }
    });
    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape') return;
      if (document.body.classList.contains('nav-open')) { closeMenu(); menu.focus(); }
      if (preferences && preferences.open) { preferences.open = false; preferences.querySelector('summary').focus(); }
    });
    narrow.addEventListener('change', closeMenu);
    if (preferences) preferences.addEventListener('toggle', function () { if (preferences.open) closeMenu(); });
  }
  window.addEventListener('pagehide', function () { closeMenu(); if (preferences) preferences.open = false; });

  var reveals = Array.from(document.querySelectorAll('[data-reveal]'));
  var stage = document.querySelector('[data-scroll-stage]');
  var journey = document.querySelector('[data-journey]');
  var chapters = Array.from(document.querySelectorAll('[data-chapter]'));
  var observer = null, frame = 0;
  function revealSetup() {
    if (observer) observer.disconnect();
    root.classList.remove('reveal-enabled');
    if (reduced.matches || !('IntersectionObserver' in window)) return;
    try {
      observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          observer.unobserve(entry.target);
        });
      }, {rootMargin: '0px 0px -25px 0px', threshold: 0.05});
      reveals.forEach(function (element) { observer.observe(element); });
      root.classList.add('reveal-enabled');
    } catch (_) { root.classList.remove('reveal-enabled'); }
  }
  function updateScroll() {
    frame = 0;
    if (document.hidden || reduced.matches) return;
    var rect = stage ? stage.getBoundingClientRect() : null;
    var nearest = -1, distance = Infinity;
    chapters.forEach(function (chapter, index) {
      var bounds = chapter.getBoundingClientRect();
      var delta = Math.abs(bounds.top + bounds.height / 2 - window.innerHeight / 2);
      if (delta < distance) { nearest = index; distance = delta; }
    });
    if (rect && rect.bottom > 0 && rect.top < window.innerHeight) {
      var progress = Math.max(0, Math.min(1, (window.innerHeight - rect.top) / (window.innerHeight + rect.height)));
      stage.style.setProperty('--stage-shift', ((progress - 0.5) * 40).toFixed(2) + 'px');
    }
    if (journey && nearest >= 0) journey.dataset.activeChapter = String(nearest);
  }
  function queueScroll() { if (!frame && (stage || journey) && !reduced.matches) frame = requestAnimationFrame(updateScroll); }
  reduced.addEventListener('change', function () {
    revealSetup();
    if (reduced.matches && stage) stage.style.removeProperty('--stage-shift');
    queueScroll();
  });
  window.addEventListener('scroll', queueScroll, {passive: true});
  window.addEventListener('resize', queueScroll, {passive: true});
  window.addEventListener('pageshow', queueScroll);
  document.addEventListener('visibilitychange', function () {
    if (document.hidden && frame) { cancelAnimationFrame(frame); frame = 0; }
    else queueScroll();
  });
  document.querySelectorAll('[data-use-device]').forEach(function (button) {
    button.addEventListener('click', function () {
      var form = document.querySelector('form[action="/actions/mobile-profile"]');
      if (!form) return;
      form.elements.device_id.value = button.dataset.useDevice;
      form.elements.platform.value = button.dataset.platform;
      form.elements.id.focus();
      form.scrollIntoView({behavior: reduced.matches ? 'instant' : 'smooth', block: 'center'});
    });
  });
  document.querySelectorAll('.mobile-plan-builder').forEach(function (form) {
    var steps = form.querySelector('[data-mobile-plan-steps]');
    var template = form.querySelector('[data-mobile-step-template]');
    var add = form.querySelector('[data-add-mobile-step]');
    function updateSteps() {
      var rows = Array.from(steps.children);
      form.elements.step_count.value = String(rows.length);
      add.disabled = rows.length >= 30;
      rows.forEach(function (row, index) {
        var heading = row.querySelector('.step-heading');
        if (index && heading) heading.textContent = (document.documentElement.lang.startsWith('zh') ? '操作 ' : 'Action ') + (index + 1);
        if (!index) return;
        row.querySelectorAll('[name]').forEach(function (input) {
          input.name = input.name.replace(/^step(?:__INDEX__|\d+)_/, 'step' + index + '_');
        });
      });
      updateModes();
    }
    function updateModes() {
      var selected = form.elements.profile.selectedOptions[0];
      var ios = selected && selected.dataset.platform === 'ios';
      form.querySelectorAll('select[name="mode"], select[name$="_mode"]').forEach(function (select) {
        Array.from(select.options).forEach(function (option) {
          option.hidden = option.disabled = ios ? option.value !== 'keyboard' : option.value === 'keyboard';
        });
        if (!select.selectedOptions.length || select.selectedOptions[0].disabled) select.value = ios ? 'keyboard' : 'semantic';
      });
    }
    add.addEventListener('click', function () {
      if (steps.children.length >= 30) return;
      steps.appendChild(template.content.cloneNode(true));
      updateSteps();
      steps.lastElementChild.querySelector('select').focus();
    });
    steps.addEventListener('click', function (event) {
      var button = event.target.closest('[data-remove-mobile-step]');
      if (button) { button.closest('.plan-step').remove(); updateSteps(); }
    });
    form.elements.profile.addEventListener('change', updateModes);
    updateSteps();
  });
  var evaluation = document.querySelector('[data-module="agent-evaluation"]');
  if (evaluation) {
    evaluation.querySelectorAll('form').forEach(function (form) {
      var pendingFiles = 0;
      function updateConditionalFields() {
        var assetKind = form.elements.namedItem('asset_kind'), template = form.querySelector('[data-eval-asset-template]');
        if (assetKind && template) {
          var templateURL = new URL(template.href);
          templateURL.searchParams.set('kind', assetKind.value);
          template.href = templateURL.toString();
        }
        form.querySelectorAll('[data-eval-when]').forEach(function (group) {
          var rule = group.dataset.evalWhen.split(':'), control = form.elements.namedItem(rule[0]);
          group.hidden = !control || control.value !== rule[1];
        });
        form.querySelectorAll('[data-eval-when] input,[data-eval-when] select').forEach(function (control) {
          control.disabled = Boolean(control.closest('[hidden]'));
        });
      }
      form.addEventListener('change', updateConditionalFields);
      updateConditionalFields();
      function fileBusy(delta) {
        pendingFiles += delta;
        form.querySelectorAll('button:not([type]),button[type="submit"]').forEach(function (button) { button.disabled = pendingFiles > 0; });
      }
      form.querySelectorAll('[data-eval-file]').forEach(function (input) {
        var generation = 0;
        input.addEventListener('change', function () {
          generation += 1;
          var requestGeneration = generation, file = input.files[0], name = input.dataset.evalFile;
          var destination = form.elements.namedItem(name), output = input.parentElement.querySelector('output');
          destination.value = ''; input.setCustomValidity('');
          if (!file) { output.textContent = '未选择文件'; return; }
          if (file.size > 4 * 1024 * 1024) { input.setCustomValidity('文件不能超过 4 MiB，请拆分后导入。'); input.reportValidity(); return; }
          var filename = form.elements.namedItem(name + '_filename');
          if (!filename) { filename = document.createElement('input'); filename.type = 'hidden'; filename.name = name + '_filename'; form.appendChild(filename); }
          filename.value = file.name;
          output.textContent = '正在读取…'; fileBusy(1);
          var reader = new FileReader();
          reader.onload = function () {
            if (requestGeneration !== generation) return;
            var value = String(reader.result).replace(/^\uFEFF/, '');
            if (file.name.toLowerCase().endsWith('.json')) {
              try { JSON.parse(value); } catch (_) { input.setCustomValidity('无法解析该文件，请选择有效的配置或记录文件。'); output.textContent = '文件格式有误'; return; }
            }
            destination.value = value;
            output.textContent = file.name + ' · ' + Math.max(1, Math.round(file.size / 1024)) + ' KB · 已就绪';
          };
          reader.onerror = function () { if (requestGeneration === generation) { input.setCustomValidity('文件读取失败，请重新选择。'); output.textContent = '读取失败'; } };
          reader.onloadend = function () { fileBusy(-1); };
          reader.readAsText(file, 'utf-8');
        });
      });
      form.addEventListener('submit', function (event) {
        if (pendingFiles) { event.preventDefault(); return; }
        var maximum = Number(evaluation.dataset.requestLimit || 20000000);
        var bytes = new TextEncoder().encode(new URLSearchParams(new FormData(form)).toString()).length;
        if (bytes > maximum) {
          event.preventDefault();
          var input = form.querySelector('[data-eval-file]');
          if (input) { input.setCustomValidity('本次导入超过请求大小限制，请拆分文件后重试。'); input.reportValidity(); }
        }
      });
    });
    evaluation.querySelectorAll('[data-eval-phases]').forEach(function (editor) {
      var rows = editor.querySelector('[data-eval-phase-rows]'), add = editor.querySelector('[data-eval-add-phase]');
      function updateRemoveButtons() {
        rows.querySelectorAll('[data-eval-remove-phase]').forEach(function (button) { button.disabled = rows.children.length <= 1; });
        add.disabled = rows.children.length >= 100;
      }
      add.addEventListener('click', function () {
        if (rows.children.length >= 100) return;
        var next = Math.max.apply(null, Array.from(rows.querySelectorAll('[name="phase_index"]')).map(function (input) { return Number(input.value); })) + 1;
        var clone = rows.lastElementChild.cloneNode(true);
        clone.querySelectorAll('[name]').forEach(function (input) {
          if (input.name === 'phase_index') { input.value = String(next); return; }
          input.name = input.name.replace(/^phase_\d+_/, 'phase_' + next + '_');
          if (input.name.endsWith('_id')) input.value = 'phase-' + (next + 1);
        });
        rows.appendChild(clone); updateRemoveButtons(); clone.querySelector('input:not([type="hidden"])').focus();
      });
      rows.addEventListener('click', function (event) {
        var button = event.target.closest('[data-eval-remove-phase]');
        if (button && rows.children.length > 1) { button.closest('[data-eval-phase]').remove(); updateRemoveButtons(); }
      });
      updateRemoveButtons();
    });
  }
  revealSetup(); queueScroll();
})();
