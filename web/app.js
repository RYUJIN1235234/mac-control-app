/* Mac Control — Remote Web Dashboard Client
 * Pure vanilla JS (no CDN / no build step).
 * Security: All dynamic strings are rendered exclusively via textContent and safe DOM nodes.
 */

(function () {
  "use strict";

  const API_HEALTH = "/api/health";
  const API_GAME_STORAGE = "/api/modules/game-storage";
  const API_SYSTEM_AI = "/api/modules/system-ai";
  const AUTO_REFRESH_INTERVAL_MS = 10000;
  const CONTEXT_LENGTH_PRESETS = [2048, 4096, 8192, 16384, 32768, 65536, 131072];

  const ERROR_MESSAGES_KO = {
    confirm_required: "안전 확인이 필요합니다. 미리보기 확인 후 다시 시도해 주세요.",
    volume_not_ejectable: "내장 볼륨 또는 추출 불가 볼륨은 안전 추출할 수 없습니다.",
    volume_not_mounted: "현재 마운트되지 않은 볼륨입니다.",
    eject_failed: "볼륨 추출에 실패했습니다. 볼륨을 사용 중인 앱이나 파일이 있는지 확인해 주세요.",
    app_not_installed: "해당 .app 파일이 디스크에 설치되어 있지 않습니다.",
    launch_failed: "앱 실행에 실패했습니다.",
    duplicate_id: "이미 동일한 ID가 등록되어 있습니다.",
    duplicate_path: "이미 동일한 경로의 볼륨이 등록되어 있습니다.",
    invalid_app_path: "유효한 .app 경로가 아닙니다. (/Applications, ~/Applications, /Volumes 하위 .app만 허용)",
    invalid_data_path: "허용되지 않은 데이터 폴더 경로입니다. (/Volumes/<볼륨>/<폴더>, ~/Games 등)",
    invalid_volume_path: "볼륨 경로는 '/' (추출 불가) 또는 '/Volumes/<볼륨명>' 형식만 허용됩니다.",
    invalid_volume: "루트 볼륨('/')은 추출 가능으로 설정할 수 없습니다.",
    invalid_volume_id: "선택한 연결 볼륨을 찾을 수 없습니다.",
    path_traversal: "상위 경로 이동('..')은 보안상 허용되지 않습니다.",
    symlink_escape: "심볼릭 링크가 허용된 경로 외부를 가리켜 거부되었습니다.",
    arbitrary_path_forbidden: "임의 경로 삭제는 보안상 차단됩니다.",
    target_not_allowed: "허용 목록에 등록되지 않은 정리 대상입니다.",
    module_disabled: "해당 모듈이 현재 비활성화되어 있습니다.",
    module_unavailable: "해당 모듈을 초기화할 수 없습니다.",
    client_ip_forbidden: "허용되지 않은 네트워크(로컬 또는 Tailscale 전용)에서의 접근입니다.",
    host_forbidden: "허용되지 않은 Host 헤더 요청입니다.",
    origin_forbidden: "허용되지 않은 출처(Origin)에서의 요청입니다.",
    cross_site_forbidden: "교차 사이트 요청이 보안 정책에 의해 차단되었습니다.",
    unsupported_media_type: "JSON 형식(Content-Type: application/json) 요청만 허용됩니다.",
    invalid_action: "허용되지 않은 제어 명령입니다.",
    invalid_model_key: "유효하지 않은 모델 키 형식입니다.",
    invalid_context_length: "컨텍스트 길이는 2,048 ~ 131,072 범위의 정수여야 합니다.",
    model_not_installed: "설치된 lms 모델 목록에 존재하지 않는 모델입니다.",
    model_not_loaded: "현재 메모리에 로드되어 있지 않은 모델입니다.",
    lms_not_installed: "lms CLI가 설치되어 있지 않거나 실행할 수 없습니다.",
    lms_timeout: "lms 명령 실행 시간이 초과되었습니다.",
    lms_command_failed: "lms 명령 실행 중 오류가 발생했습니다.",
    not_found: "요청한 항목을 찾을 수 없습니다.",
  };

  const MODULE_META = {
    game_storage: {
      label: "게임 · SD카드",
      defaultDescription: "게임 런처, 외장 SD카드 용량 모니터링, 안전 추출 및 임시 파일 정리를 관리합니다.",
    },
    system_ai: {
      label: "시스템 · 로컬 AI",
      defaultDescription: "Apple Silicon 시스템 리소스(RAM/CPU/업타임) 모니터링 및 로컬 AI(lms) 서버·모델을 제어합니다.",
    },
  };

  const state = {
    health: null,
    overview: null,
    cleanupPreview: null,
    systemAiOverview: null,
    systemAiError: null,
    selectedCleanupIds: new Set(),
    activeTab: "game_storage",
    autoRefresh: true,
    refreshTimerId: null,
    isRefreshing: false,
    modalOpen: false,
    modalLocked: false,
    lastUpdatedAt: null,
    launchingAppIds: new Set(),
    lmsServerBusy: false,
    lmsUnloadAllBusy: false,
    lmsModelBusyKeys: new Set(),
    selectedContextByModel: new Map(),
  };

  // Cached DOM references
  const dom = {};

  // ---------------------------------------------------------------------------
  // Safe DOM construction helper (uses createElement and textContent only)
  // ---------------------------------------------------------------------------
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === undefined || value === null || value === false) continue;
        if (key === "className") {
          node.className = value;
        } else if (key === "text") {
          node.textContent = String(value);
        } else if (key === "dataset" && typeof value === "object") {
          for (const [dk, dv] of Object.entries(value)) {
            if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
          }
        } else if (key.startsWith("on") && typeof value === "function") {
          node.addEventListener(key.slice(2).toLowerCase(), value);
        } else if (key === "checked" || key === "disabled" || key === "selected" || key === "required") {
          node[key] = Boolean(value);
        } else if (key === "value") {
          node.value = String(value);
        } else {
          node.setAttribute(key, value === true ? "" : String(value));
        }
      }
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      if (child instanceof Node) {
        node.appendChild(child);
      } else {
        node.appendChild(document.createTextNode(String(child)));
      }
    }
    return node;
  }

  // ---------------------------------------------------------------------------
  // Formatting & error helpers
  // ---------------------------------------------------------------------------
  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
      return "-";
    }
    if (bytes === 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    let val = bytes;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    const digits = idx === 0 ? 0 : val >= 100 ? 0 : val >= 10 ? 1 : 2;
    return `${val.toFixed(digits)} ${units[idx]}`;
  }

  function formatTime(date) {
    if (!(date instanceof Date)) return "";
    return date.toLocaleTimeString("ko-KR", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  }

  function formatApiError(err) {
    if (!err) return "알 수 없는 오류가 발생했습니다.";
    const code = err.code || "";
    const ko = ERROR_MESSAGES_KO[code];
    const serverMsg = err.serverMessage || err.message || "";
    if (ko && serverMsg && serverMsg !== ko) {
      return `${ko} (${serverMsg})`;
    }
    return ko || serverMsg || "요청 처리 중 오류가 발생했습니다.";
  }

  // ---------------------------------------------------------------------------
  // HTTP JSON API client
  // ---------------------------------------------------------------------------
  async function apiRequest(method, path, payload) {
    const upperMethod = String(method || "GET").toUpperCase();
    const options = {
      method: upperMethod,
      headers: {
        Accept: "application/json",
      },
      cache: "no-store",
    };
    const isMutatingBodyMethod = upperMethod === "POST" || upperMethod === "PUT" || upperMethod === "PATCH";
    if (payload !== undefined || isMutatingBodyMethod) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload !== undefined ? payload : {});
    }

    let response;
    try {
      response = await fetch(path, options);
    } catch (networkErr) {
      const error = new Error("백엔드 서버에 연결할 수 없습니다.");
      error.code = "network_error";
      error.isNetworkError = true;
      error.cause = networkErr;
      throw error;
    }

    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }

    if (!response.ok || (data && data.ok === false)) {
      const errObj = data && data.error ? data.error : {};
      const error = new Error(errObj.message || `HTTP ${response.status}`);
      error.status = response.status;
      error.code = errObj.code || `http_${response.status}`;
      error.serverMessage = errObj.message || `HTTP ${response.status}`;
      error.details = errObj.details || {};
      throw error;
    }

    return data;
  }

  // ---------------------------------------------------------------------------
  // Toast notifications
  // ---------------------------------------------------------------------------
  function showToast(type, title, message, durationMs) {
    const timeout = durationMs || 4500;
    const closeBtn = el(
      "button",
      {
        type: "button",
        className: "icon-btn",
        "aria-label": "알림 닫기",
        onClick: () => toast.remove(),
      },
      "×"
    );

    const toast = el(
      "div",
      { className: `toast toast--${type}` },
      el(
        "div",
        { className: "toast-body" },
        el("div", { className: "toast-title", text: title }),
        message ? el("div", { className: "toast-msg", text: message }) : null
      ),
      closeBtn
    );

    dom.toastContainer.appendChild(toast);
    window.setTimeout(() => {
      if (toast.isConnected) toast.remove();
    }, timeout);
  }

  // ---------------------------------------------------------------------------
  // Modal manager
  // ---------------------------------------------------------------------------
  function setModalLocked(locked) {
    state.modalLocked = Boolean(locked);
    if (dom.modalCloseBtn) {
      dom.modalCloseBtn.disabled = state.modalLocked;
    }
  }

  function openModal({ title, badgeText, badgeDanger, bodyNodes, footerNodes }) {
    state.modalOpen = true;
    setModalLocked(false);
    dom.modalTitle.textContent = title || "";

    if (badgeText) {
      dom.modalBadge.textContent = badgeText;
      dom.modalBadge.className = badgeDanger ? "modal-badge modal-badge--danger" : "modal-badge";
      dom.modalBadge.hidden = false;
    } else {
      dom.modalBadge.hidden = true;
    }

    dom.modalBody.replaceChildren(...(bodyNodes || []));
    dom.modalFooter.replaceChildren(...(footerNodes || []));
    setModalError(null);
    dom.modalBackdrop.hidden = false;
    dom.modalDialog.focus();
  }

  function setModalError(message) {
    if (!message) {
      dom.modalError.hidden = true;
      dom.modalError.textContent = "";
      return;
    }
    dom.modalError.textContent = String(message);
    dom.modalError.hidden = false;
  }

  function closeModal(options) {
    const force = Boolean(options && options.force === true);
    if (state.modalLocked && !force) return;
    state.modalOpen = false;
    setModalLocked(false);
    dom.modalBackdrop.hidden = true;
    dom.modalBody.replaceChildren();
    dom.modalFooter.replaceChildren();
    setModalError(null);
  }

  // ---------------------------------------------------------------------------
  // Global status & header rendering
  // ---------------------------------------------------------------------------
  function setConnectionStatus(status, label) {
    dom.connectionPill.className = `status-pill status-pill--${status}`;
    dom.connectionLabel.textContent = label;
  }

  function setGlobalBanner(message, variant) {
    if (!message) {
      dom.globalBanner.hidden = true;
      dom.globalBanner.textContent = "";
      return;
    }
    dom.globalBanner.className = variant === "warn" ? "global-banner global-banner--warn" : "global-banner";
    dom.globalBanner.textContent = message;
    dom.globalBanner.hidden = false;
  }

  function updateAutoRefreshButton() {
    dom.btnAutoRefresh.setAttribute("aria-pressed", state.autoRefresh ? "true" : "false");
    dom.autoRefreshLabel.textContent = state.autoRefresh ? "자동 10초" : "자동 꺼짐";
  }

  function startAutoRefreshLoop() {
    if (state.refreshTimerId !== null) {
      window.clearInterval(state.refreshTimerId);
      state.refreshTimerId = null;
    }
    if (!state.autoRefresh) return;
    state.refreshTimerId = window.setInterval(() => {
      if (!document.hidden && !state.modalOpen && !state.isRefreshing) {
        refreshAll({ silent: true });
      }
    }, AUTO_REFRESH_INTERVAL_MS);
  }

  // ---------------------------------------------------------------------------
  // Dynamic module tabs from GET /api/health
  // ---------------------------------------------------------------------------
  function renderModuleTabs() {
    const available = (state.health && state.health.available_modules) || {
      game_storage: { enabled: true, status: "active", api_prefix: API_GAME_STORAGE, error: null },
      system_ai: { enabled: true, status: "active", api_prefix: API_SYSTEM_AI, error: null },
    };

    const orderedKeys = Object.keys(available);
    if (!orderedKeys.includes("game_storage")) orderedKeys.unshift("game_storage");
    if (!orderedKeys.includes("system_ai")) orderedKeys.push("system_ai");

    if (!orderedKeys.includes(state.activeTab)) {
      state.activeTab = orderedKeys[0];
    }

    const buttons = orderedKeys.map((modKey) => {
      const info = available[modKey] || { enabled: false, status: "disabled" };
      const meta = MODULE_META[modKey] || { label: modKey };
      const isSelected = state.activeTab === modKey;

      let badgeText = "";
      let badgeClass = "tab-badge";
      if (info.status === "active" && info.enabled) {
        badgeText = "활성";
        badgeClass = "tab-badge tab-badge--active";
      } else if (info.status === "error") {
        badgeText = "오류";
        badgeClass = "tab-badge tab-badge--error";
      } else {
        badgeText = "비활성";
      }

      return el(
        "button",
        {
          id: `tab-${modKey}`,
          type: "button",
          role: "tab",
          className: isSelected ? "tab-btn tab-btn--active" : "tab-btn",
          "aria-selected": isSelected ? "true" : "false",
          onClick: () => switchTab(modKey),
        },
        el("span", { text: meta.label }),
        el("span", { className: badgeClass, text: badgeText })
      );
    });

    dom.moduleTabs.replaceChildren(...buttons);
    renderActiveTabPanel();
  }

  function switchTab(modKey) {
    state.activeTab = modKey;
    renderModuleTabs();
    const enabled = (state.health && Array.isArray(state.health.enabled_modules)) ? state.health.enabled_modules : [];
    if (modKey === "system_ai" && enabled.includes("system_ai") && !state.systemAiOverview && !state.isRefreshing) {
      refreshSystemAiOnly();
    }
  }

  function renderActiveTabPanel() {
    const available = (state.health && state.health.available_modules) || {};
    const activeInfo = available[state.activeTab];

    dom.panelGameStorage.hidden = true;
    dom.panelSystemAi.hidden = true;
    dom.panelModuleUnavailable.hidden = true;

    if (state.activeTab === "game_storage") {
      if (activeInfo && (!activeInfo.enabled || activeInfo.status !== "active")) {
        showUnavailablePanel("게임 · SD카드", activeInfo);
      } else {
        dom.panelGameStorage.hidden = false;
      }
      return;
    }

    if (state.activeTab === "system_ai") {
      if (activeInfo && (!activeInfo.enabled || activeInfo.status !== "active")) {
        showUnavailablePanel("시스템 · 로컬 AI", activeInfo);
      } else {
        dom.panelSystemAi.hidden = false;
        renderSystemAiPanel();
      }
      return;
    }

    showUnavailablePanel((MODULE_META[state.activeTab] && MODULE_META[state.activeTab].label) || state.activeTab, activeInfo);
  }

  function showUnavailablePanel(label, info) {
    const status = (info && info.status) || "disabled";
    dom.unavailableBadge.textContent = status === "error" ? "모듈 오류" : "비활성화됨";
    dom.unavailableTitle.textContent = `${label} 모듈을 사용할 수 없습니다`;
    dom.unavailableDesc.textContent =
      status === "error"
        ? `모듈 초기화 중 오류가 발생했습니다: ${(info && info.error) || "알 수 없는 오류"}`
        : "설정(config.json) 또는 환경변수에서 해당 모듈이 비활성화되어 있습니다. 다른 모듈과 코어 서버는 정상 동작합니다.";
    dom.panelModuleUnavailable.hidden = false;
  }

  // ---------------------------------------------------------------------------
  // Module 2: System & Local AI (system_ai) rendering & controls
  // ---------------------------------------------------------------------------
  function formatPressureKo(level) {
    if (level === "critical") return { label: "위험 (Critical)", badgeClass: "badge badge--danger" };
    if (level === "warn") return { label: "주의 (Warn)", badgeClass: "badge badge--warning" };
    return { label: "정상 (Normal)", badgeClass: "badge badge--success" };
  }

  function formatNumber(num) {
    if (typeof num !== "number" || !Number.isFinite(num)) return "-";
    return num.toLocaleString("ko-KR");
  }

  function getContextOptionsForModel(model) {
    const maxCtx =
      typeof model.max_context_length === "number" && Number.isFinite(model.max_context_length)
        ? Math.min(131072, Math.max(2048, model.max_context_length))
        : 131072;
    const options = CONTEXT_LENGTH_PRESETS.filter((v) => v <= maxCtx);
    if (options.length === 0) options.push(2048);
    return options;
  }

  function getSelectedContextForModel(model) {
    const options = getContextOptionsForModel(model);
    const saved = state.selectedContextByModel.get(model.model_key);
    if (typeof saved === "number" && options.includes(saved)) {
      return saved;
    }
    if (options.includes(32768)) return 32768;
    if (options.includes(16384)) return 16384;
    return options[options.length - 1];
  }

  function findLoadedMatchForInstalled(installedModel, loadedModels) {
    const candidateKeys = new Set([installedModel.model_key]);
    if (installedModel.selected_variant) candidateKeys.add(installedModel.selected_variant);
    for (const v of installedModel.variants || []) {
      candidateKeys.add(v);
    }
    return (
      (loadedModels || []).find(
        (lm) => candidateKeys.has(lm.model_key) || candidateKeys.has(lm.identifier)
      ) || null
    );
  }

  function renderSystemAiPanel() {
    if (state.systemAiError) {
      dom.systemAiErrorBanner.textContent = `시스템 · 로컬 AI 상태를 불러오는 중 오류가 발생했습니다: ${state.systemAiError}`;
      dom.systemAiErrorBanner.hidden = false;
    } else {
      dom.systemAiErrorBanner.hidden = true;
      dom.systemAiErrorBanner.textContent = "";
    }

    const data = state.systemAiOverview;
    if (!data) return;

    renderSystemAiSummary(data);
    renderSystemResources(data.system);
    renderLmsControlSection(data.lms, data.opencode);
    renderLoadedModels(data.lms);
    renderInstalledModels(data.lms);
  }

  function renderSystemAiSummary(data) {
    const system = data.system || {};
    const mem = system.memory || {};
    const lms = data.lms || {};
    const server = lms.server || {};
    const summary = data.summary || {};

    const memPct =
      typeof mem.used_percent === "number" && Number.isFinite(mem.used_percent)
        ? mem.used_percent
        : summary.memory_used_percent;
    const pressure = formatPressureKo(mem.pressure_level || summary.memory_pressure);

    dom.kpiSysMem.textContent = typeof memPct === "number" ? `${memPct.toFixed(1)}%` : "-";
    dom.kpiSysMemSub.textContent = `압박 수준: ${pressure.label}`;

    if (!lms.installed) {
      dom.kpiLmsServer.textContent = "미설치";
      dom.kpiLmsServerSub.textContent = "lms CLI 없음";
    } else if (server.running) {
      dom.kpiLmsServer.textContent = "실행 중";
      dom.kpiLmsServerSub.textContent = server.port ? `포트 ${server.port}` : "lms 서버 ON";
    } else {
      dom.kpiLmsServer.textContent = "중지됨";
      dom.kpiLmsServerSub.textContent = server.status_text || "stopped";
    }

    const loadedCount = (lms.loaded_models || []).length;
    const installedCount = (lms.installed_models || []).length;
    dom.kpiLmsModels.textContent = `${loadedCount} / ${installedCount}`;
    dom.kpiLmsModelsSub.textContent =
      loadedCount > 0 ? `${loadedCount}개 메모리 로드됨` : "현재 로드된 모델 없음";

    dom.kpiSysUptime.textContent = system.uptime_human || "-";
    dom.kpiSysUptimeSub.textContent = system.hostname || "-";
  }

  function renderSystemResources(system) {
    if (!system) {
      dom.systemStatusContainer.replaceChildren(
        el("div", { className: "surface-box empty-state", text: "시스템 리소스 정보를 불러올 수 없습니다." })
      );
      return;
    }

    const cpu = system.cpu || {};
    const loadAvg = cpu.load_avg || {};
    const mem = system.memory || {};
    const breakdown = mem.breakdown_bytes || {};
    const pressure = formatPressureKo(mem.pressure_level);

    dom.systemChipBadge.textContent = cpu.chip || "Apple Silicon";
    dom.systemHostnameHint.textContent = system.hostname ? `호스트: ${system.hostname}` : "";

    const pct =
      typeof mem.used_percent === "number" && Number.isFinite(mem.used_percent)
        ? Math.max(0, Math.min(100, mem.used_percent))
        : 0;

    let fillClass = "progress-fill";
    if (mem.pressure_level === "critical" || pct >= 90) fillClass += " progress-fill--danger";
    else if (mem.pressure_level === "warn" || pct >= 75) fillClass += " progress-fill--warn";

    const memCard = el(
      "article",
      { className: "card" },
      el(
        "div",
        { className: "card-top" },
        el(
          "div",
          { className: "card-heading" },
          el(
            "div",
            { className: "card-title-row" },
            el("h3", { className: "card-title", text: "통합 메모리 (RAM)" }),
            el("span", { className: pressure.badgeClass, text: pressure.label })
          ),
          el("p", {
            className: "card-path",
            text: `전체 ${formatBytes(mem.total_bytes)} · 페이지 크기 ${formatBytes(mem.page_size_bytes)}`,
          })
        )
      ),
      el(
        "div",
        { className: "progress-block" },
        el(
          "div",
          { className: "progress-header" },
          el("span", { text: `사용 중 ${formatBytes(mem.used_bytes)} / ${formatBytes(mem.total_bytes)}` }),
          el("span", { className: "progress-percent", text: `${pct.toFixed(1)}%` })
        ),
        el(
          "div",
          {
            className: "progress-track",
            role: "progressbar",
            "aria-label": "메모리 사용률",
            "aria-valuenow": String(Math.round(pct)),
            "aria-valuemin": "0",
            "aria-valuemax": "100",
          },
          el("div", { className: fillClass, style: `width: ${pct}%` })
        ),
        el(
          "div",
          { className: "progress-stats" },
          el("span", { text: `여유 메모리 ${formatBytes(mem.free_bytes)}` }),
          el("span", { text: `압박 단계: ${mem.pressure_level || "normal"}` })
        )
      ),
      el(
        "div",
        { className: "mem-breakdown-grid" },
        el(
          "div",
          { className: "mem-breakdown-item" },
          el("span", { className: "mem-breakdown-key", text: "활성" }),
          el("span", { className: "mem-breakdown-val", text: formatBytes(breakdown.active) })
        ),
        el(
          "div",
          { className: "mem-breakdown-item" },
          el("span", { className: "mem-breakdown-key", text: "비활성" }),
          el("span", { className: "mem-breakdown-val", text: formatBytes(breakdown.inactive) })
        ),
        el(
          "div",
          { className: "mem-breakdown-item" },
          el("span", { className: "mem-breakdown-key", text: "고정" }),
          el("span", { className: "mem-breakdown-val", text: formatBytes(breakdown.wired) })
        ),
        el(
          "div",
          { className: "mem-breakdown-item" },
          el("span", { className: "mem-breakdown-key", text: "압축" }),
          el("span", { className: "mem-breakdown-val", text: formatBytes(breakdown.compressed) })
        ),
        el(
          "div",
          { className: "mem-breakdown-item" },
          el("span", { className: "mem-breakdown-key", text: "여유" }),
          el("span", { className: "mem-breakdown-val", text: formatBytes(breakdown.free) })
        )
      )
    );

    const fmtLoad = (v) => (typeof v === "number" && Number.isFinite(v) ? v.toFixed(2) : "-");

    const cpuCard = el(
      "article",
      { className: "card" },
      el(
        "div",
        { className: "card-top" },
        el(
          "div",
          { className: "card-heading" },
          el(
            "div",
            { className: "card-title-row" },
            el("h3", { className: "card-title", text: "CPU · 호스트 상태" }),
            el("span", { className: "badge badge--info", text: `${cpu.cores || "-"}코어` })
          ),
          el("p", { className: "card-path", text: cpu.chip || "Unknown CPU" })
        )
      ),
      el(
        "div",
        { className: "load-avg-grid" },
        el(
          "div",
          { className: "load-avg-box" },
          el("span", { className: "load-avg-label", text: "Load Avg (1분)" }),
          el("strong", { className: "load-avg-value", text: fmtLoad(loadAvg["1m"]) })
        ),
        el(
          "div",
          { className: "load-avg-box" },
          el("span", { className: "load-avg-label", text: "Load Avg (5분)" }),
          el("strong", { className: "load-avg-value", text: fmtLoad(loadAvg["5m"]) })
        ),
        el(
          "div",
          { className: "load-avg-box" },
          el("span", { className: "load-avg-label", text: "Load Avg (15분)" }),
          el("strong", { className: "load-avg-value", text: fmtLoad(loadAvg["15m"]) })
        )
      ),
      el(
        "div",
        { className: "detail-list" },
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "호스트명" }),
          el("span", { className: "detail-val detail-val--mono", text: system.hostname || "-" })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "업타임" }),
          el("span", { className: "detail-val", text: system.uptime_human || "-" })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "프로세서" }),
          el("span", { className: "detail-val", text: `${cpu.chip || "-"} (${cpu.cores || "-"} Cores)` })
        )
      )
    );

    dom.systemStatusContainer.replaceChildren(memCard, cpuCard);
  }

  function renderLmsControlSection(lms, opencode) {
    const lmsInfo = lms || { installed: false, server: {}, installed_models: [], loaded_models: [], errors: [] };
    const server = lmsInfo.server || {};
    const installed = Boolean(lmsInfo.installed);
    const running = Boolean(server.running);

    dom.lmsStatusBadge.textContent = !installed
      ? "lms 미설치"
      : running
        ? server.port
          ? `ON :${server.port}`
          : "ON"
        : "OFF";

    const serverBadges = [
      el("span", {
        className: installed ? "badge badge--success" : "badge badge--danger",
        text: installed ? "lms 설치됨" : "lms 미설치",
      }),
    ];

    if (installed) {
      if (running) {
        serverBadges.push(
          el("span", { className: "badge badge--success" }, el("span", { className: "running-dot" }), "서버 ON")
        );
      } else if (server.status_text === "error") {
        serverBadges.push(el("span", { className: "badge badge--danger", text: "상태 오류" }));
      } else {
        serverBadges.push(el("span", { className: "badge badge--muted", text: "서버 OFF" }));
      }
      if (running && server.port) {
        serverBadges.push(el("span", { className: "badge badge--info", text: `포트 ${server.port}` }));
      }
    }

    const warningMessages = [];
    if (server.error) warningMessages.push(String(server.error));
    for (const msg of lmsInfo.errors || []) {
      const s = String(msg);
      if (s && !warningMessages.includes(s)) warningMessages.push(s);
    }

    const nextAction = running ? "stop" : "start";
    const toggleBtnLabel = state.lmsServerBusy
      ? running
        ? "서버 중지 중..."
        : "서버 시작 중..."
      : running
        ? "서버 중지"
        : "서버 시작";

    const lmsCard = el(
      "article",
      { className: "card" },
      el(
        "div",
        { className: "card-top" },
        el(
          "div",
          { className: "card-heading" },
          el("h3", { className: "card-title", text: "LM Studio (lms) 서버" }),
          el("div", { className: "badges-row", style: "margin-top: 6px;" }, ...serverBadges)
        )
      ),
      el(
        "div",
        { className: "detail-list" },
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "실행 파일" }),
          el("span", { className: "detail-val detail-val--mono", text: lmsInfo.binary_path || "찾을 수 없음" })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "서버 상태" }),
          el("span", { className: "detail-val", text: running ? "실행 중 (ON)" : server.status_text || "중지됨 (OFF)" })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "수신 포트" }),
          el("span", { className: "detail-val detail-val--mono", text: server.port ? String(server.port) : "-" })
        )
      ),
      warningMessages.length > 0
        ? el(
            "div",
            { className: "lms-warning-list" },
            ...warningMessages.map((msg) => el("div", { className: "notice-box", text: msg }))
          )
        : null,
      el(
        "div",
        { className: "card-footer" },
        el("span", {
          className: "form-help",
          text: installed ? "lms server start / stop 원격 제어" : "이 Mac에 LM Studio CLI(lms)를 설치해 주세요",
        }),
        el(
          "div",
          { className: "card-footer-actions" },
          el(
            "button",
            {
              type: "button",
              className: running ? "btn btn--danger btn--sm" : "btn btn--primary btn--sm",
              disabled: !installed || state.lmsServerBusy,
              onClick: () => handleLmsServerAction(nextAction),
            },
            toggleBtnLabel
          )
        )
      )
    );

    // OpenCode integration status card
    const oc = opencode || { config_path: "~/.config/opencode/opencode.json", exists: false, readable: false, valid_json: null };
    let ocBadge;
    if (oc.exists && oc.readable && oc.valid_json === true) {
      ocBadge = el("span", { className: "badge badge--success", text: "설정 파일 정상" });
    } else if (oc.exists && !oc.readable) {
      ocBadge = el("span", { className: "badge badge--warning", text: "읽기 권한 없음" });
    } else if (oc.exists && oc.valid_json === false) {
      ocBadge = el("span", { className: "badge badge--danger", text: "JSON 문법 오류" });
    } else {
      ocBadge = el("span", { className: "badge badge--muted", text: "설정 파일 없음" });
    }

    // Default model display: prefer explicit opencode default_model if backend ever supplies it;
    // otherwise display currently loaded or primary installed LLM model while noting config secrets stay hidden.
    const loadedLlms = (lmsInfo.loaded_models || []).filter((m) => m.type !== "embedding");
    const installedLlms = (lmsInfo.installed_models || []).filter((m) => m.type !== "embedding");
    const activeDefaultModel =
      oc.default_model ||
      oc.model ||
      (loadedLlms[0] ? `${loadedLlms[0].display_name} (${loadedLlms[0].model_key})` : null) ||
      (installedLlms[0] ? `${installedLlms[0].display_name} (${installedLlms[0].model_key})` : null) ||
      "감지된 로컬 모델 없음";

    const jsonStatusText =
      oc.valid_json === true ? "유효한 JSON" : oc.valid_json === false ? "문법 오류" : "-";

    const opencodeCard = el(
      "article",
      { className: "card" },
      el(
        "div",
        { className: "card-top" },
        el(
          "div",
          { className: "card-heading" },
          el("h3", { className: "card-title", text: "OpenCode 연동 상태" }),
          el(
            "div",
            { className: "badges-row", style: "margin-top: 6px;" },
            ocBadge,
            el("span", {
              className: oc.exists ? "badge badge--info" : "badge badge--muted",
              text: oc.exists ? "설정 존재" : "미구성",
            })
          )
        )
      ),
      el(
        "div",
        { className: "detail-list" },
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "설정 경로" }),
          el("span", { className: "detail-val detail-val--mono", text: oc.config_path || "-" })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "파일 / JSON 상태" }),
          el("span", {
            className: "detail-val",
            text: oc.exists ? `존재함 · ${oc.readable ? "읽기 가능" : "읽기 불가"} · ${jsonStatusText}` : "설정 파일 없음",
          })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "기본 로컬 모델" }),
          el("span", { className: "detail-val", text: activeDefaultModel })
        )
      ),
      el(
        "div",
        { className: "card-footer" },
        el("span", {
          className: "form-help",
          text: "보안 정책상 OpenCode 설정 원문과 API 키·토큰은 서버에서 절대 노출되지 않습니다.",
        })
      )
    );

    dom.lmsControlContainer.replaceChildren(lmsCard, opencodeCard);
  }

  function renderLoadedModels(lms) {
    const lmsInfo = lms || { installed: false, loaded_models: [] };
    const loaded = lmsInfo.loaded_models || [];
    dom.loadedModelsCountBadge.textContent = String(loaded.length);
    dom.btnUnloadAllModels.disabled = !lmsInfo.installed || loaded.length === 0 || state.lmsUnloadAllBusy;
    dom.btnUnloadAllModels.textContent = state.lmsUnloadAllBusy ? "전체 언로드 중..." : "전체 언로드";

    if (!lmsInfo.installed) {
      dom.loadedModelsContainer.replaceChildren(
        el("div", { className: "empty-state", text: "lms CLI가 설치되어 있지 않아 로드된 모델을 조회할 수 없습니다." })
      );
      return;
    }

    if (loaded.length === 0) {
      dom.loadedModelsContainer.replaceChildren(
        el("div", { className: "empty-state", text: "현재 메모리에 로드된 모델이 없습니다. 아래 설치된 모델 목록에서 로드할 수 있습니다." })
      );
      return;
    }

    const rows = loaded.map((model) => {
      const busy = state.lmsModelBusyKeys.has(model.identifier) || state.lmsModelBusyKeys.has(model.model_key) || state.lmsUnloadAllBusy;
      const badges = [
        el("span", { className: "badge badge--success" }, el("span", { className: "running-dot" }), model.status || "로드됨"),
        el("span", { className: "badge badge--muted", text: model.type || "llm" }),
      ];
      if (typeof model.context_length === "number") {
        badges.push(el("span", { className: "badge badge--info", text: `컨텍스트 ${formatNumber(model.context_length)}` }));
      }
      if (typeof model.size_bytes === "number") {
        badges.push(el("span", { className: "badge badge--muted", text: formatBytes(model.size_bytes) }));
      }
      if (typeof model.ttl_seconds === "number") {
        badges.push(el("span", { className: "badge badge--muted", text: `TTL ${model.ttl_seconds}s` }));
      }

      return el(
        "div",
        { className: "loaded-model-row" },
        el(
          "div",
          { className: "loaded-model-main" },
          el(
            "div",
            { className: "card-title-row" },
            el("strong", { className: "process-name", text: model.display_name || model.identifier }),
            ...badges
          ),
          el("div", { className: "card-path", text: model.identifier })
        ),
        el(
          "button",
          {
            type: "button",
            className: "btn btn--danger-ghost btn--sm",
            disabled: busy,
            onClick: () => handleUnloadModel(model.identifier, model.display_name || model.identifier),
          },
          busy ? "처리 중..." : "언로드"
        )
      );
    });

    dom.loadedModelsContainer.replaceChildren(el("div", { className: "process-list" }, ...rows));
  }

  function renderInstalledModels(lms) {
    const lmsInfo = lms || { installed: false, installed_models: [], loaded_models: [] };
    const installed = lmsInfo.installed_models || [];
    const loaded = lmsInfo.loaded_models || [];
    dom.installedModelsCountBadge.textContent = String(installed.length);

    if (!lmsInfo.installed) {
      dom.installedModelsContainer.replaceChildren(
        el("div", { className: "surface-box empty-state", text: "lms CLI가 설치되어 있지 않습니다." })
      );
      return;
    }

    if (installed.length === 0) {
      dom.installedModelsContainer.replaceChildren(
        el("div", { className: "surface-box empty-state", text: "설치된 lms 모델이 없습니다." })
      );
      return;
    }

    const cards = installed.map((model) => {
      const loadedMatch = findLoadedMatchForInstalled(model, loaded);
      const isLoaded = Boolean(loadedMatch);
      const isBusy =
        state.lmsModelBusyKeys.has(model.model_key) ||
        (loadedMatch && state.lmsModelBusyKeys.has(loadedMatch.identifier)) ||
        state.lmsUnloadAllBusy;

      const badges = [];
      if (isLoaded) {
        badges.push(el("span", { className: "badge badge--success" }, el("span", { className: "running-dot" }), "로드됨"));
      } else {
        badges.push(el("span", { className: "badge badge--muted", text: "대기 중" }));
      }
      if (model.params_string) {
        badges.push(el("span", { className: "badge badge--info", text: model.params_string }));
      }
      if (model.quantization) {
        badges.push(el("span", { className: "badge badge--warning", text: model.quantization }));
      }
      if (model.type) {
        badges.push(el("span", { className: "badge badge--muted", text: model.type }));
      }
      if (model.vision) {
        badges.push(el("span", { className: "badge badge--info", text: "Vision" }));
      }
      if (model.trained_for_tool_use) {
        badges.push(el("span", { className: "badge badge--info", text: "Tool Use" }));
      }

      const ctxOptions = getContextOptionsForModel(model);
      const selectedCtx = getSelectedContextForModel(model);
      const ctxSelect = el(
        "select",
        {
          className: "ctx-select",
          "aria-label": `${model.display_name} 컨텍스트 길이 선택`,
          disabled: isBusy,
          onChange: (event) => {
            const parsed = Number(event.target.value);
            if (Number.isFinite(parsed)) {
              state.selectedContextByModel.set(model.model_key, parsed);
            }
          },
        },
        ...ctxOptions.map((val) =>
          el("option", {
            value: String(val),
            text: formatNumber(val),
            selected: val === selectedCtx,
          })
        )
      );

      const actionButtons = [
        el(
          "button",
          {
            type: "button",
            className: "btn btn--primary btn--sm",
            disabled: isBusy,
            onClick: () => handleLoadModel(model.model_key, Number(ctxSelect.value), model.display_name),
          },
          isBusy ? "처리 중..." : isLoaded ? "다시 로드" : "로드"
        ),
      ];

      if (isLoaded && loadedMatch) {
        actionButtons.push(
          el(
            "button",
            {
              type: "button",
              className: "btn btn--danger-ghost btn--sm",
              disabled: isBusy,
              onClick: () => handleUnloadModel(loadedMatch.identifier, model.display_name),
            },
            "언로드"
          )
        );
      }

      return el(
        "article",
        { className: "card" },
        el(
          "div",
          { className: "card-top" },
          el(
            "div",
            { className: "card-heading" },
            el("h3", { className: "card-title", text: model.display_name || model.model_key }),
            el("p", { className: "card-path", text: model.model_key }),
            el("div", { className: "badges-row", style: "margin-top: 8px;" }, ...badges)
          )
        ),
        el(
          "div",
          { className: "detail-list" },
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "모델 크기" }),
            el("span", { className: "detail-val", text: formatBytes(model.size_bytes) })
          ),
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "양자화 / 포맷" }),
            el("span", {
              className: "detail-val",
              text: [model.quantization, model.format].filter(Boolean).join(" · ") || "-",
            })
          ),
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "최대 컨텍스트" }),
            el("span", {
              className: "detail-val detail-val--mono",
              text: typeof model.max_context_length === "number" ? formatNumber(model.max_context_length) : "-",
            })
          ),
          isLoaded && loadedMatch && typeof loadedMatch.context_length === "number"
            ? el(
                "div",
                { className: "detail-row" },
                el("span", { className: "detail-key", text: "현재 로드 컨텍스트" }),
                el("span", { className: "detail-val detail-val--mono", text: formatNumber(loadedMatch.context_length) })
              )
            : null
        ),
        el(
          "div",
          { className: "card-footer" },
          el(
            "div",
            { className: "ctx-select-group" },
            el("span", { className: "ctx-label", text: "컨텍스트" }),
            ctxSelect
          ),
          el("div", { className: "model-controls" }, ...actionButtons)
        )
      );
    });

    dom.installedModelsContainer.replaceChildren(...cards);
  }

  async function handleLmsServerAction(action) {
    if (state.lmsServerBusy) return;
    state.lmsServerBusy = true;
    renderSystemAiPanel();

    try {
      const res = await apiRequest("POST", `${API_SYSTEM_AI}/lms/server`, { action });
      const label = action === "start" ? "lms 서버 시작 완료" : "lms 서버 중지 완료";
      const detail =
        res.output ||
        (res.server && res.server.running && res.server.port
          ? `포트 ${res.server.port}에서 실행 중`
          : action === "stop"
            ? "로컬 AI 서버가 중지되었습니다."
            : "로컬 AI 서버가 시작되었습니다.");
      showToast("success", label, detail, 5500);
      await refreshSystemAiOnly();
    } catch (err) {
      showToast("error", action === "start" ? "lms 서버 시작 실패" : "lms 서버 중지 실패", formatApiError(err), 6500);
    } finally {
      state.lmsServerBusy = false;
      renderSystemAiPanel();
    }
  }

  async function handleLoadModel(modelKey, contextLength, displayName) {
    if (state.lmsModelBusyKeys.has(modelKey)) return;
    state.lmsModelBusyKeys.add(modelKey);
    renderSystemAiPanel();

    const payload = {
      action: "load",
      model_key: modelKey,
    };
    if (typeof contextLength === "number" && Number.isFinite(contextLength)) {
      payload.context_length = contextLength;
    }

    try {
      const res = await apiRequest("POST", `${API_SYSTEM_AI}/lms/model`, payload);
      const ctxText = payload.context_length ? ` (컨텍스트 ${formatNumber(payload.context_length)})` : "";
      showToast("success", "모델 로드 완료", `${displayName || modelKey}${ctxText}`, 6000);
      if (state.systemAiOverview && state.systemAiOverview.lms && Array.isArray(res.loaded_models)) {
        state.systemAiOverview.lms.loaded_models = res.loaded_models;
      }
      await refreshSystemAiOnly();
    } catch (err) {
      showToast("error", `${displayName || modelKey} 로드 실패`, formatApiError(err), 7000);
    } finally {
      state.lmsModelBusyKeys.delete(modelKey);
      renderSystemAiPanel();
    }
  }

  async function handleUnloadModel(modelKey, displayName) {
    if (state.lmsModelBusyKeys.has(modelKey)) return;
    state.lmsModelBusyKeys.add(modelKey);
    renderSystemAiPanel();

    try {
      const res = await apiRequest("POST", `${API_SYSTEM_AI}/lms/model`, {
        action: "unload",
        model_key: modelKey,
      });
      showToast("info", "모델 언로드 완료", `${displayName || modelKey} 모델이 메모리에서 해제되었습니다.`, 5000);
      if (state.systemAiOverview && state.systemAiOverview.lms && Array.isArray(res.loaded_models)) {
        state.systemAiOverview.lms.loaded_models = res.loaded_models;
      }
      await refreshSystemAiOnly();
    } catch (err) {
      showToast("error", `${displayName || modelKey} 언로드 실패`, formatApiError(err), 6500);
    } finally {
      state.lmsModelBusyKeys.delete(modelKey);
      renderSystemAiPanel();
    }
  }

  async function handleUnloadAllModels() {
    if (state.lmsUnloadAllBusy) return;
    state.lmsUnloadAllBusy = true;
    renderSystemAiPanel();

    try {
      const res = await apiRequest("POST", `${API_SYSTEM_AI}/lms/model`, {
        action: "unload",
        all: true,
      });
      showToast("info", "전체 모델 언로드 완료", res.output || "로드된 모든 모델이 메모리에서 해제되었습니다.", 5000);
      if (state.systemAiOverview && state.systemAiOverview.lms && Array.isArray(res.loaded_models)) {
        state.systemAiOverview.lms.loaded_models = res.loaded_models;
      }
      await refreshSystemAiOnly();
    } catch (err) {
      showToast("error", "전체 모델 언로드 실패", formatApiError(err), 6500);
    } finally {
      state.lmsUnloadAllBusy = false;
      renderSystemAiPanel();
    }
  }

  async function refreshSystemAiOnly() {
    try {
      state.systemAiOverview = await apiRequest("GET", `${API_SYSTEM_AI}/overview`);
      state.systemAiError = null;
      renderSystemAiPanel();
    } catch (err) {
      state.systemAiError = formatApiError(err);
      renderSystemAiPanel();
    }
  }

  // ---------------------------------------------------------------------------
  // Render: KPI Summary
  // ---------------------------------------------------------------------------
  function renderSummary() {
    const summary = state.overview && state.overview.summary;
    if (!summary) return;

    dom.kpiVolumes.textContent = `${summary.mounted_volumes} / ${summary.total_volumes}`;
    dom.kpiVolumesSub.textContent =
      summary.mounted_volumes === summary.total_volumes ? "모든 볼륨 연결됨" : "일부 볼륨 미마운트";

    dom.kpiApps.textContent = `${summary.installed_apps} / ${summary.total_apps}`;
    dom.kpiAppsSub.textContent = `등록된 앱 ${summary.total_apps}개`;

    dom.kpiProcesses.textContent = `${summary.running_processes}개`;
    dom.kpiProcessesSub.textContent = summary.running_processes > 0 ? "게임 · Wine 동작 중" : "실행 중인 항목 없음";

    dom.kpiGameData.textContent = formatBytes(summary.total_game_data_bytes);
    dom.kpiGameDataSub.textContent = "등록된 앱 데이터 합계";
  }

  // ---------------------------------------------------------------------------
  // Render: Storage Volumes
  // ---------------------------------------------------------------------------
  function renderVolumes() {
    const volumes = (state.overview && state.overview.volumes) || [];
    dom.volumesCountBadge.textContent = String(volumes.length);

    if (volumes.length === 0) {
      dom.volumesContainer.replaceChildren(
        el("div", { className: "surface-box empty-state", text: "등록된 볼륨이 없습니다. '+ 볼륨 추가' 버튼으로 디스크나 SD카드를 등록해 보세요." })
      );
      return;
    }

    const cards = volumes.map((vol) => {
      const mounted = Boolean(vol.mounted);
      const ejectable = Boolean(vol.ejectable);
      const pct =
        typeof vol.used_percent === "number" && Number.isFinite(vol.used_percent)
          ? Math.max(0, Math.min(100, vol.used_percent))
          : null;

      let fillClass = "progress-fill";
      if (pct !== null && pct >= 90) fillClass += " progress-fill--danger";
      else if (pct !== null && pct >= 80) fillClass += " progress-fill--warn";

      const progressSection = mounted && pct !== null
        ? el(
            "div",
            { className: "progress-block" },
            el(
              "div",
              { className: "progress-header" },
              el("span", { text: `사용 중 ${formatBytes(vol.used_bytes)} / ${formatBytes(vol.total_bytes)}` }),
              el("span", { className: "progress-percent", text: `${pct.toFixed(1)}%` })
            ),
            el(
              "div",
              { className: "progress-track", role: "progressbar", "aria-valuenow": String(Math.round(pct)), "aria-valuemin": "0", "aria-valuemax": "100" },
              el("div", { className: fillClass, style: `width: ${pct}%` })
            ),
            el(
              "div",
              { className: "progress-stats" },
              el("span", { text: `여유 공간 ${formatBytes(vol.free_bytes)}` }),
              el("span", { text: `ID: ${vol.id}` })
            )
          )
        : el(
            "div",
            { className: "progress-block" },
            el(
              "div",
              { className: "progress-header" },
              el("span", { text: "볼륨이 현재 연결되어 있지 않습니다." }),
              el("span", { className: "progress-percent", text: "-" })
            ),
            el("div", { className: "progress-track" }, el("div", { className: "progress-fill", style: "width: 0%" })),
            el(
              "div",
              { className: "progress-stats" },
              el("span", { text: "SD카드 또는 외장 드라이브를 연결하면 용량이 표시됩니다." }),
              el("span", { text: `ID: ${vol.id}` })
            )
          );

      const actionButtons = [];
      if (ejectable) {
        actionButtons.push(
          el(
            "button",
            {
              type: "button",
              className: "btn btn--warning btn--sm",
              disabled: !mounted,
              title: mounted ? "실행 중인 Wine 프로세스를 먼저 확인한 뒤 안전하게 추출합니다" : "마운트된 볼륨만 추출할 수 있습니다",
              onClick: () => startSafeEjectFlow(vol),
            },
            mounted ? "안전 추출" : "추출 불가 (미마운트)"
          )
        );
      }

      actionButtons.push(
        el(
          "button",
          {
            type: "button",
            className: "btn btn--danger-ghost btn--sm",
            onClick: () => openDeleteVolumeModal(vol),
          },
          "목록에서 삭제"
        )
      );

      return el(
        "article",
        { className: "card" },
        el(
          "div",
          { className: "card-top" },
          el(
            "div",
            { className: "card-heading" },
            el(
              "div",
              { className: "card-title-row" },
              el("h3", { className: "card-title", text: vol.name }),
              el("span", {
                className: mounted ? "badge badge--success" : "badge badge--muted",
                text: mounted ? "마운트됨" : "미마운트",
              }),
              el("span", {
                className: ejectable ? "badge badge--info" : "badge badge--muted",
                text: ejectable ? "외장 · 추출 가능" : "내장",
              })
            ),
            el("p", { className: "card-path", text: vol.path })
          )
        ),
        progressSection,
        el(
          "div",
          { className: "card-footer" },
          el("span", {
            className: "form-help",
            text: ejectable ? "추출 전 실행 프로세스를 사전 점검합니다" : "시스템 기본 볼륨 (추출 불가)",
          }),
          el("div", { className: "card-footer-actions" }, ...actionButtons)
        )
      );
    });

    dom.volumesContainer.replaceChildren(...cards);
  }

  // ---------------------------------------------------------------------------
  // Render: App Launcher Cards
  // ---------------------------------------------------------------------------
  function renderApps() {
    const apps = (state.overview && state.overview.apps) || [];
    const volumesById = new Map(((state.overview && state.overview.volumes) || []).map((v) => [v.id, v]));
    dom.appsCountBadge.textContent = String(apps.length);

    if (apps.length === 0) {
      dom.appsContainer.replaceChildren(
        el("div", { className: "surface-box empty-state", text: "등록된 앱이 없습니다. '+ 앱 추가' 버튼으로 macOS .app 런처를 추가해 보세요." })
      );
      return;
    }

    const cards = apps.map((app) => {
      const installed = Boolean(app.installed);
      const running = Boolean(app.running);
      const isLaunching = state.launchingAppIds.has(app.id);
      const linkedVol = app.volume_id ? volumesById.get(app.volume_id) : null;

      let dataSizeText = "미지정";
      if (app.data_path) {
        dataSizeText = app.data_exists ? formatBytes(app.data_size_bytes) : "폴더 없음 (미연결)";
      }

      const badges = [
        el("span", {
          className: installed ? "badge badge--success" : "badge badge--danger",
          text: installed ? "설치됨" : "미설치",
        }),
      ];

      if (running) {
        badges.push(
          el("span", { className: "badge badge--info" }, el("span", { className: "running-dot" }), "실행 중")
        );
      }
      if (app.category) {
        badges.push(el("span", { className: "badge badge--muted", text: app.category }));
      }

      const detailRows = [
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "앱 경로" }),
          el("span", { className: "detail-val detail-val--mono", text: app.app_path })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "데이터 폴더" }),
          el("span", { className: "detail-val detail-val--mono", text: app.data_path || "미지정" })
        ),
        el(
          "div",
          { className: "detail-row" },
          el("span", { className: "detail-key", text: "데이터 용량" }),
          el("span", { className: "detail-val", text: dataSizeText })
        ),
      ];

      if (linkedVol) {
        detailRows.push(
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "연결 볼륨" }),
            el("span", { className: "detail-val", text: linkedVol.name })
          )
        );
      }

      return el(
        "article",
        { className: "card" },
        el(
          "div",
          { className: "card-top" },
          el(
            "div",
            { className: "card-heading" },
            el(
              "div",
              { className: "card-title-row" },
              el("h3", { className: "card-title", text: app.name })
            ),
            el("div", { className: "badges-row", style: "margin-top: 6px;" }, ...badges)
          )
        ),
        el("div", { className: "detail-list" }, ...detailRows),
        el(
          "div",
          { className: "card-footer" },
          el("span", { className: "form-help", text: `ID: ${app.id}` }),
          el(
            "div",
            { className: "card-footer-actions" },
            el(
              "button",
              {
                type: "button",
                className: "btn btn--primary btn--sm",
                disabled: !installed || isLaunching,
                onClick: () => handleLaunchApp(app),
              },
              isLaunching ? "실행 중..." : installed ? "실행" : "미설치"
            ),
            el(
              "button",
              {
                type: "button",
                className: "btn btn--danger-ghost btn--sm",
                onClick: () => openDeleteAppModal(app),
              },
              "삭제"
            )
          )
        )
      );
    });

    dom.appsContainer.replaceChildren(...cards);
  }

  // ---------------------------------------------------------------------------
  // Render: Running Game / Wine Processes
  // ---------------------------------------------------------------------------
  function renderProcesses() {
    const processes = (state.overview && state.overview.processes) || [];
    const appsById = new Map(((state.overview && state.overview.apps) || []).map((a) => [a.id, a]));
    const volumesById = new Map(((state.overview && state.overview.volumes) || []).map((v) => [v.id, v]));

    dom.processesCountBadge.textContent = String(processes.length);

    if (processes.length === 0) {
      dom.processesContainer.replaceChildren(
        el("div", { className: "empty-state", text: "현재 실행 중인 게임 또는 Wine 프로세스가 없습니다." })
      );
      return;
    }

    const rows = processes.map((proc) => {
      const isWine = proc.kind === "wine";
      const linkedApp = proc.app_id ? appsById.get(proc.app_id) : null;
      const volBadges = (proc.using_volumes || []).map((vid) => {
        const vol = volumesById.get(vid);
        return el("span", { className: "badge badge--warning", text: `볼륨 사용: ${vol ? vol.name : vid}` });
      });

      return el(
        "div",
        { className: "process-row" },
        el(
          "div",
          { className: "process-row-head" },
          el(
            "div",
            { className: "process-identity" },
            el("span", { className: "process-name", text: proc.name || "(이름 없음)" }),
            el("span", { className: "process-pid", text: `PID ${proc.pid}` }),
            el("span", {
              className: isWine ? "badge badge--warning" : "badge badge--info",
              text: isWine ? "Wine" : "게임 앱",
            }),
            linkedApp ? el("span", { className: "badge badge--muted", text: linkedApp.name }) : null
          ),
          el("div", { className: "badges-row" }, ...volBadges)
        ),
        el("div", { className: "process-cmd", text: proc.command || "" })
      );
    });

    dom.processesContainer.replaceChildren(el("div", { className: "process-list" }, ...rows));
  }

  // ---------------------------------------------------------------------------
  // Render: Safe Cleanup Preview
  // ---------------------------------------------------------------------------
  function getCleanableTargets() {
    const targets = (state.cleanupPreview && state.cleanupPreview.targets) || [];
    return targets.filter((t) => !t.error && t.exists && (t.file_count > 0 || t.size_bytes > 0));
  }

  function syncCleanupSelectionWithTargets() {
    const validIds = new Set(getCleanableTargets().map((t) => t.id));
    for (const id of Array.from(state.selectedCleanupIds)) {
      if (!validIds.has(id)) {
        state.selectedCleanupIds.delete(id);
      }
    }
  }

  function renderCleanupPreview() {
    if (!state.cleanupPreview) {
      dom.cleanupContainer.replaceChildren(
        el("div", { className: "empty-state", text: "정리 미리보기 정보를 불러오는 중..." })
      );
      dom.cleanupFooter.hidden = true;
      dom.btnRunCleanup.disabled = true;
      return;
    }

    syncCleanupSelectionWithTargets();

    const targets = state.cleanupPreview.targets || [];
    dom.cleanupTotalBadge.textContent = formatBytes(state.cleanupPreview.total_size_bytes || 0);

    if (targets.length === 0) {
      dom.cleanupContainer.replaceChildren(
        el("div", { className: "empty-state", text: "설정에 등록된 임시 파일 정리 허용 대상이 없습니다." })
      );
      dom.cleanupFooter.hidden = true;
      dom.btnRunCleanup.disabled = true;
      return;
    }

    const rows = targets.map((target) => {
      const hasError = Boolean(target.error);
      const hasFiles = !hasError && Boolean(target.exists) && (target.file_count > 0 || target.size_bytes > 0);
      const checked = hasFiles && state.selectedCleanupIds.has(target.id);

      const checkbox = el("input", {
        type: "checkbox",
        className: "cleanup-checkbox",
        checked,
        disabled: !hasFiles,
        "aria-label": `${target.name} 정리 대상 선택`,
        onChange: (event) => {
          if (event.target.checked) {
            state.selectedCleanupIds.add(target.id);
          } else {
            state.selectedCleanupIds.delete(target.id);
          }
          updateCleanupSelectionControls();
        },
      });

      let statusBadge;
      if (hasError) {
        statusBadge = el("span", { className: "badge badge--danger", text: "점검 오류" });
      } else if (!target.exists) {
        statusBadge = el("span", { className: "badge badge--muted", text: "폴더 없음" });
      } else if (!hasFiles) {
        statusBadge = el("span", { className: "badge badge--success", text: "비어 있음" });
      } else {
        statusBadge = el("span", { className: "badge badge--warning", text: `${target.file_count}개 파일` });
      }

      return el(
        "label",
        { className: hasFiles ? "cleanup-row" : "cleanup-row cleanup-row--disabled" },
        checkbox,
        el(
          "div",
          { className: "cleanup-info" },
          el(
            "div",
            { className: "cleanup-head" },
            el(
              "div",
              { className: "badges-row" },
              el("span", { className: "cleanup-name", text: target.name }),
              statusBadge
            ),
            el(
              "div",
              { className: "cleanup-metrics" },
              el("span", { className: "cleanup-size", text: hasError ? "-" : formatBytes(target.size_bytes || 0) })
            )
          ),
          target.description ? el("p", { className: "cleanup-desc", text: target.description }) : null,
          el("div", { className: "cleanup-path", text: target.path }),
          hasError ? el("div", { className: "cleanup-error", text: `오류: ${target.error}` }) : null
        )
      );
    });

    dom.cleanupContainer.replaceChildren(el("div", { className: "cleanup-list" }, ...rows));
    updateCleanupSelectionControls();
  }

  function updateCleanupSelectionControls() {
    const cleanable = getCleanableTargets();
    const selectedTargets = cleanable.filter((t) => state.selectedCleanupIds.has(t.id));
    const selectedFiles = selectedTargets.reduce((sum, t) => sum + (t.file_count || 0), 0);
    const selectedBytes = selectedTargets.reduce((sum, t) => sum + (t.size_bytes || 0), 0);

    dom.btnRunCleanup.disabled = selectedTargets.length === 0;
    dom.btnToggleCleanupAll.disabled = cleanable.length === 0;
    dom.btnToggleCleanupAll.textContent =
      cleanable.length > 0 && selectedTargets.length === cleanable.length ? "선택 해제" : "전체 선택";

    dom.cleanupFooter.hidden = false;
    if (selectedTargets.length === 0) {
      dom.cleanupSelectionSummary.textContent =
        cleanable.length > 0
          ? `정리 가능한 대상 ${cleanable.length}개 중 정리할 항목을 체크해 주세요.`
          : "현재 정리할 임시 파일이 없습니다.";
    } else {
      dom.cleanupSelectionSummary.textContent = `선택됨: ${selectedTargets.length}개 항목 · ${selectedFiles}개 파일 · 예상 확보 용량 ${formatBytes(selectedBytes)}`;
    }
  }

  // ---------------------------------------------------------------------------
  // Action: Safe Volume Eject (MANDATORY dry_run=true -> Modal -> confirm=true)
  // ---------------------------------------------------------------------------
  async function startSafeEjectFlow(volume) {
    let stopWine = true;
    let isExecuting = false;

    const previewContainer = el("div", { className: "form-stack" });
    const confirmBtn = el("button", {
      type: "button",
      className: "btn btn--danger",
      disabled: true,
      text: "확인 후 안전 추출 실행",
    });
    const cancelBtn = el(
      "button",
      {
        type: "button",
        className: "btn btn--secondary",
        onClick: () => {
          if (!isExecuting) closeModal();
        },
      },
      "취소"
    );

    openModal({
      title: `${volume.name} 안전 추출`,
      badgeText: "사전 점검",
      badgeDanger: false,
      bodyNodes: [
        el("div", { className: "notice-box notice-box--info", text: "볼륨을 사용 중인 Wine 및 게임 프로세스를 확인하는 중입니다..." }),
        previewContainer,
      ],
      footerNodes: [cancelBtn, confirmBtn],
    });

    async function loadDryRunPreview() {
      setModalError(null);
      confirmBtn.disabled = true;
      previewContainer.replaceChildren(
        el("div", { className: "empty-state", text: "dry_run 사전 점검 요청 중..." })
      );

      let dryData;
      try {
        dryData = await apiRequest(
          "POST",
          `${API_GAME_STORAGE}/volumes/${encodeURIComponent(volume.id)}/eject`,
          {
            dry_run: true,
            stop_wine: stopWine,
            force_kill_timeout_sec: 5,
          }
        );
      } catch (err) {
        previewContainer.replaceChildren();
        setModalError(formatApiError(err));
        return;
      }

      const wineProcs = dryData.wine_processes_to_stop || [];
      const winePids = new Set(wineProcs.map((p) => p.pid));

      // Combine backend dry_run.other_blocking_processes with any non-Wine overview processes on this volume.
      const blockingByPid = new Map();
      for (const proc of dryData.other_blocking_processes || []) {
        if (proc && typeof proc.pid === "number" && !winePids.has(proc.pid)) {
          blockingByPid.set(proc.pid, proc);
        }
      }
      for (const proc of (state.overview && state.overview.processes) || []) {
        if (
          proc &&
          typeof proc.pid === "number" &&
          (proc.using_volumes || []).includes(volume.id) &&
          !winePids.has(proc.pid) &&
          !blockingByPid.has(proc.pid)
        ) {
          blockingByPid.set(proc.pid, proc);
        }
      }
      const otherBlockingProcs = Array.from(blockingByPid.values());
      const plannedActions = dryData.planned_actions || [];

      const nodes = [];

      // Volume target info
      nodes.push(
        el(
          "div",
          { className: "detail-list" },
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "대상 볼륨" }),
            el("span", { className: "detail-val", text: `${dryData.volume.name}` })
          ),
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "마운트 경로" }),
            el("span", { className: "detail-val detail-val--mono", text: dryData.volume.path })
          ),
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "현재 상태" }),
            el("span", { className: "detail-val", text: dryData.mounted ? "마운트됨" : "미마운트 (추출 불가)" })
          )
        )
      );

      if (!dryData.mounted) {
        nodes.push(
          el("div", {
            className: "notice-box notice-box--danger",
            text: "이 볼륨은 이미 언마운트되었거나 연결되어 있지 않습니다.",
          })
        );
      }

      // Stop Wine checkbox (re-runs dry_run when toggled)
      const stopWineCheckbox = el("input", {
        type: "checkbox",
        checked: stopWine,
        onChange: (event) => {
          stopWine = Boolean(event.target.checked);
          loadDryRunPreview();
        },
      });
      nodes.push(
        el(
          "label",
          { className: "checkbox-field" },
          stopWineCheckbox,
          el(
            "div",
            { className: "checkbox-text" },
            el("strong", { text: "추출 전 Wine 프로세스 안전 종료 (SIGTERM)" }),
            el("span", { className: "checkbox-sub", text: "이 볼륨을 사용 중인 wineserver/Wine 프로세스를 먼저 정상 종료한 뒤 diskutil eject를 실행합니다." })
          )
        )
      );

      // Wine processes to stop list
      const wineSectionTitle = el("h4", {
        className: "modal-section-title",
        text: `종료 예정 Wine 프로세스 (${wineProcs.length}개)`,
      });
      if (wineProcs.length > 0) {
        const items = wineProcs.map((proc) =>
          el(
            "li",
            { className: "preview-item" },
            el(
              "div",
              { className: "preview-item-top" },
              el("strong", { text: proc.name || "wine" }),
              el("span", { className: "process-pid", text: `PID ${proc.pid}` })
            ),
            el("div", { className: "preview-mono", text: proc.command || "" })
          )
        );
        nodes.push(el("div", null, wineSectionTitle, el("ul", { className: "preview-list" }, ...items)));
      } else {
        nodes.push(
          el(
            "div",
            null,
            wineSectionTitle,
            el("div", {
              className: "notice-box notice-box--info",
              text: stopWine
                ? "이 볼륨을 점유 중인 Wine 프로세스가 감지되지 않았습니다."
                : "Wine 프로세스 자동 종료 옵션이 꺼져 있습니다.",
            })
          )
        );
      }

      // Non-Wine game / other blocking processes holding files on this volume
      if (otherBlockingProcs.length > 0) {
        const blockingItems = otherBlockingProcs.map((proc) => {
          const kindLabel = proc.kind === "game" ? "게임 앱" : "기타 점유 프로세스";
          const kindBadgeClass = proc.kind === "game" ? "badge badge--info" : "badge badge--warning";
          return el(
            "li",
            { className: "preview-item" },
            el(
              "div",
              { className: "preview-item-top" },
              el(
                "div",
                { className: "badges-row" },
                el("strong", { text: proc.name || "알 수 없는 프로세스" }),
                el("span", { className: kindBadgeClass, text: kindLabel })
              ),
              el("span", { className: "process-pid", text: `PID ${proc.pid}` })
            ),
            el("div", { className: "preview-mono", text: proc.command || "(실행 명령 정보 없음)" })
          );
        });
        nodes.push(
          el(
            "div",
            null,
            el("h4", {
              className: "modal-section-title",
              text: `주의: 기타 볼륨 점유 프로세스 (${otherBlockingProcs.length}개)`,
            }),
            el("div", {
              className: "notice-box",
              style: "margin-bottom: 8px;",
              text: "아래 프로세스들은 자동 종료되지 않으며 볼륨을 사용 중입니다. 저장되지 않은 작업을 마치고 먼저 종료하지 않으면 추출이 실패할 수 있습니다.",
            }),
            el("ul", { className: "preview-list" }, ...blockingItems)
          )
        );
      }

      // Planned actions from backend dry_run
      if (plannedActions.length > 0) {
        const actionItems = plannedActions.map((act) =>
          el("li", { className: "preview-item" }, el("span", { className: "preview-mono", text: act }))
        );
        nodes.push(
          el(
            "div",
            null,
            el("h4", { className: "modal-section-title", text: "실행 예정 작업 순서" }),
            el("ul", { className: "preview-list" }, ...actionItems)
          )
        );
      }

      // Warning banner
      nodes.push(
        el("div", {
          className: "notice-box notice-box--danger",
          text: "재확인 후 '확인 후 안전 추출 실행'을 누르면 위 작업이 실제로 실행됩니다.",
        })
      );

      // Update modal header notice & body
      dom.modalBody.replaceChildren(previewContainer);
      previewContainer.replaceChildren(...nodes);
      confirmBtn.disabled = !dryData.mounted;
    }

    confirmBtn.addEventListener("click", async () => {
      if (isExecuting) return;
      isExecuting = true;
      setModalLocked(true);
      setModalError(null);
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      confirmBtn.textContent = "추출 실행 중...";

      try {
        const result = await apiRequest(
          "POST",
          `${API_GAME_STORAGE}/volumes/${encodeURIComponent(volume.id)}/eject`,
          {
            dry_run: false,
            confirm: true,
            stop_wine: stopWine,
            force_kill_timeout_sec: 5,
          }
        );

        const stoppedCount = (result.stopped_processes || []).length;
        const detail =
          (result.eject_result && result.eject_result.stdout) ||
          (stoppedCount > 0 ? `Wine 프로세스 ${stoppedCount}개 종료 후 추출 완료` : "볼륨이 안전하게 추출되었습니다.");

        closeModal({ force: true });
        showToast("success", `${volume.name} 안전 추출 완료`, detail, 6000);
        await refreshAll({ silent: true });
      } catch (err) {
        isExecuting = false;
        setModalLocked(false);
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        confirmBtn.textContent = "확인 후 안전 추출 실행";
        setModalError(formatApiError(err));
      }
    });

    await loadDryRunPreview();
  }

  // ---------------------------------------------------------------------------
  // Action: Add Volume Modal
  // ---------------------------------------------------------------------------
  function openAddVolumeModal() {
    const nameInput = el("input", {
      type: "text",
      className: "form-input",
      placeholder: "예: 외장 SSD",
      required: true,
      maxlength: "120",
    });
    const pathInput = el("input", {
      type: "text",
      className: "form-input form-input--mono",
      placeholder: "예: /Volumes/ExternalSSD",
      required: true,
    });
    const ejectableInput = el("input", {
      type: "checkbox",
      checked: true,
    });
    const idInput = el("input", {
      type: "text",
      className: "form-input form-input--mono",
      placeholder: "비워두면 이름에서 자동 생성 (예: external-ssd)",
    });

    pathInput.addEventListener("input", () => {
      const trimmed = pathInput.value.trim();
      if (trimmed === "/") {
        ejectableInput.checked = false;
        ejectableInput.disabled = true;
      } else {
        ejectableInput.disabled = false;
      }
    });

    const submitBtn = el("button", { type: "button", className: "btn btn--primary", text: "볼륨 추가" });
    const cancelBtn = el("button", { type: "button", className: "btn btn--secondary", onClick: () => closeModal(), text: "취소" });

    // Mounted external disks (/Volumes/*) that are not registered yet: one click to add.
    const discoverList = el("div", { className: "discover-list" }, el("span", { className: "form-help", text: "연결된 외장 디스크를 찾는 중..." }));
    async function loadDiscoveredVolumes() {
      let candidates = [];
      try {
        const res = await apiRequest("GET", `${API_GAME_STORAGE}/volumes/discover`);
        candidates = Array.isArray(res.candidates) ? res.candidates : [];
      } catch (err) {
        discoverList.replaceChildren(el("span", { className: "form-help", text: `외장 디스크 탐색 실패: ${formatApiError(err)}` }));
        return;
      }
      if (candidates.length === 0) {
        discoverList.replaceChildren(
          el("span", { className: "form-help", text: "등록되지 않은 외장 디스크가 없습니다. 디스크를 연결하거나 아래에 직접 입력하세요." })
        );
        return;
      }
      discoverList.replaceChildren(
        ...candidates.map((cand) => {
          const usage = cand.disk_usage;
          const detail = usage
            ? `${cand.path} · 여유 ${formatBytes(usage.free_bytes)} / ${formatBytes(usage.total_bytes)}`
            : cand.path;
          return el(
            "div",
            { className: "discover-item" },
            el("div", { className: "discover-item__text" }, el("strong", { text: cand.name }), el("span", { className: "form-help", text: detail })),
            el("button", {
              type: "button",
              className: "btn btn--secondary btn--sm",
              text: "+ 추가",
              onClick: () => {
                nameInput.value = cand.name;
                pathInput.value = cand.path;
                ejectableInput.checked = cand.ejectable !== false;
                ejectableInput.disabled = false;
                if (typeof form.requestSubmit === "function") form.requestSubmit();
                else form.dispatchEvent(new Event("submit", { cancelable: true }));
              },
            })
          );
        })
      );
    }

    const form = el(
      "form",
      {
        className: "form-stack",
        onSubmit: async (event) => {
          event.preventDefault();
          setModalError(null);

          const name = nameInput.value.trim();
          const path = pathInput.value.trim();
          const id = idInput.value.trim();
          if (!name || !path) {
            setModalError("볼륨 이름과 경로를 입력해 주세요.");
            return;
          }

          const payload = {
            name,
            path,
            ejectable: path === "/" ? false : Boolean(ejectableInput.checked),
          };
          if (id) payload.id = id;

          submitBtn.disabled = true;
          submitBtn.textContent = "추가 중...";
          try {
            const res = await apiRequest("POST", `${API_GAME_STORAGE}/volumes`, payload);
            closeModal();
            showToast("success", "볼륨 추가 완료", `${res.volume.name} (${res.volume.path})`);
            await refreshAll({ silent: true });
          } catch (err) {
            submitBtn.disabled = false;
            submitBtn.textContent = "볼륨 추가";
            setModalError(formatApiError(err));
          }
        },
      },
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label", text: "연결된 외장 디스크" }),
        discoverList
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label" }, "볼륨 이름", el("span", { className: "form-required", text: "*" })),
        nameInput
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label" }, "마운트 경로", el("span", { className: "form-required", text: "*" })),
        pathInput,
        el("span", { className: "form-help", text: "허용 형식: '/' (내장 전용) 또는 '/Volumes/<볼륨명>' 1단계 마운트 경로" })
      ),
      el(
        "label",
        { className: "checkbox-field" },
        ejectableInput,
        el(
          "div",
          { className: "checkbox-text" },
          el("strong", { text: "안전 추출 허용 (외장 디스크/SD카드)" }),
          el("span", { className: "checkbox-sub", text: "체크 시 안전 추출 버튼이 활성화됩니다. 루트('/')는 추출 불가입니다." })
        )
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label", text: "사용자 지정 ID (선택)" }),
        idInput,
        el("span", { className: "form-help", text: "영문 소문자, 숫자, '-', '_'만 허용됩니다." })
      )
    );

    submitBtn.addEventListener("click", () => {
      if (typeof form.requestSubmit === "function") {
        form.requestSubmit();
      } else {
        form.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });

    openModal({
      title: "새 볼륨 추가",
      bodyNodes: [form],
      footerNodes: [cancelBtn, submitBtn],
    });
    nameInput.focus();
    loadDiscoveredVolumes();
  }

  // ---------------------------------------------------------------------------
  // Action: Delete Volume Confirmation Modal
  // ---------------------------------------------------------------------------
  function openDeleteVolumeModal(volume) {
    const deleteBtn = el("button", { type: "button", className: "btn btn--danger", text: "목록에서 삭제" });
    const cancelBtn = el("button", { type: "button", className: "btn btn--secondary", onClick: () => closeModal(), text: "취소" });

    deleteBtn.addEventListener("click", async () => {
      setModalError(null);
      deleteBtn.disabled = true;
      deleteBtn.textContent = "삭제 중...";
      try {
        await apiRequest("DELETE", `${API_GAME_STORAGE}/volumes/${encodeURIComponent(volume.id)}`);
        closeModal();
        showToast("info", "볼륨 항목 삭제됨", `${volume.name} 항목이 모니터링 목록에서 제거되었습니다.`);
        await refreshAll({ silent: true });
      } catch (err) {
        deleteBtn.disabled = false;
        deleteBtn.textContent = "목록에서 삭제";
        setModalError(formatApiError(err));
      }
    });

    openModal({
      title: "볼륨 항목 삭제",
      badgeText: "설정 변경",
      bodyNodes: [
        el("div", {
          className: "notice-box notice-box--info",
          text: "Mac Control 모니터링 목록에서만 제거되며, 실제 디스크 데이터나 마운트 상태에는 전혀 영향을 주지 않습니다.",
        }),
        el(
          "div",
          { className: "detail-list" },
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "볼륨 이름" }),
            el("span", { className: "detail-val", text: volume.name })
          ),
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "경로" }),
            el("span", { className: "detail-val detail-val--mono", text: volume.path })
          )
        ),
      ],
      footerNodes: [cancelBtn, deleteBtn],
    });
  }

  // ---------------------------------------------------------------------------
  // Action: Launch App
  // ---------------------------------------------------------------------------
  async function handleLaunchApp(app) {
    if (state.launchingAppIds.has(app.id)) return;
    state.launchingAppIds.add(app.id);
    renderApps();

    try {
      await apiRequest("POST", `${API_GAME_STORAGE}/apps/${encodeURIComponent(app.id)}/launch`, {});
      showToast("success", "앱 실행 요청 완료", `${app.name} 실행을 Mac에 요청했습니다.`);
      window.setTimeout(() => refreshAll({ silent: true }), 1500);
    } catch (err) {
      showToast("error", `${app.name} 실행 실패`, formatApiError(err), 6000);
    } finally {
      state.launchingAppIds.delete(app.id);
      renderApps();
    }
  }

  // ---------------------------------------------------------------------------
  // Action: Add App Modal
  // ---------------------------------------------------------------------------
  function openAddAppModal() {
    const volumes = (state.overview && state.overview.volumes) || [];

    const nameInput = el("input", {
      type: "text",
      className: "form-input",
      placeholder: "예: My Game",
      required: true,
      maxlength: "120",
    });
    const appPathInput = el("input", {
      type: "text",
      className: "form-input form-input--mono",
      placeholder: "예: /Applications/MyGame.app",
      required: true,
    });
    const dataPathInput = el("input", {
      type: "text",
      className: "form-input form-input--mono",
      placeholder: "예: /Volumes/ExternalSSD/MyGame (선택)",
    });

    const volumeSelect = el(
      "select",
      { className: "form-select" },
      el("option", { value: "", text: "데이터 경로에서 자동 감지" }),
      ...volumes.map((v) => el("option", { value: v.id, text: `${v.name} (${v.path})` }))
    );

    const categorySelect = el(
      "select",
      { className: "form-select" },
      el("option", { value: "game", text: "game (게임)", selected: true }),
      el("option", { value: "launcher", text: "launcher (런처)" }),
      el("option", { value: "wine", text: "wine (Wine / 호환 레이어)" }),
      el("option", { value: "utility", text: "utility (유틸리티)" })
    );

    const idInput = el("input", {
      type: "text",
      className: "form-input form-input--mono",
      placeholder: "비워두면 이름에서 자동 생성",
    });

    const submitBtn = el("button", { type: "button", className: "btn btn--primary", text: "앱 추가" });
    const cancelBtn = el("button", { type: "button", className: "btn btn--secondary", onClick: () => closeModal(), text: "취소" });

    const form = el(
      "form",
      {
        className: "form-stack",
        onSubmit: async (event) => {
          event.preventDefault();
          setModalError(null);

          const name = nameInput.value.trim();
          const appPath = appPathInput.value.trim();
          const dataPath = dataPathInput.value.trim();
          const volumeId = volumeSelect.value.trim();
          const category = categorySelect.value.trim() || "game";
          const id = idInput.value.trim();

          if (!name || !appPath) {
            setModalError("앱 이름과 .app 경로를 입력해 주세요.");
            return;
          }

          const payload = {
            name,
            app_path: appPath,
            category,
          };
          if (dataPath) payload.data_path = dataPath;
          if (volumeId) payload.volume_id = volumeId;
          if (id) payload.id = id;

          submitBtn.disabled = true;
          submitBtn.textContent = "추가 중...";
          try {
            const res = await apiRequest("POST", `${API_GAME_STORAGE}/apps`, payload);
            closeModal();
            showToast("success", "앱 추가 완료", `${res.app.name} 항목이 등록되었습니다.`);
            await refreshAll({ silent: true });
          } catch (err) {
            submitBtn.disabled = false;
            submitBtn.textContent = "앱 추가";
            setModalError(formatApiError(err));
          }
        },
      },
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label" }, "앱 이름", el("span", { className: "form-required", text: "*" })),
        nameInput
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label" }, ".app 번들 경로", el("span", { className: "form-required", text: "*" })),
        appPathInput,
        el("span", { className: "form-help", text: "허용 루트: /Applications, /System/Applications, ~/Applications, /Volumes 하위 .app" })
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label", text: "게임 데이터 폴더 경로 (선택)" }),
        dataPathInput,
        el("span", { className: "form-help", text: "예: /Volumes/ExternalSSD/GameFolder (용량 집계 및 볼륨 자동 매칭에 사용)" })
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label", text: "연결 볼륨 (선택)" }),
        volumeSelect
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label", text: "카테고리" }),
        categorySelect
      ),
      el(
        "div",
        { className: "form-field" },
        el("label", { className: "form-label", text: "사용자 지정 ID (선택)" }),
        idInput
      )
    );

    submitBtn.addEventListener("click", () => {
      if (typeof form.requestSubmit === "function") {
        form.requestSubmit();
      } else {
        form.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });

    openModal({
      title: "새 앱 추가",
      bodyNodes: [form],
      footerNodes: [cancelBtn, submitBtn],
    });
    nameInput.focus();
  }

  // ---------------------------------------------------------------------------
  // Action: Delete App Confirmation Modal
  // ---------------------------------------------------------------------------
  function openDeleteAppModal(app) {
    const deleteBtn = el("button", { type: "button", className: "btn btn--danger", text: "목록에서 삭제" });
    const cancelBtn = el("button", { type: "button", className: "btn btn--secondary", onClick: () => closeModal(), text: "취소" });

    deleteBtn.addEventListener("click", async () => {
      setModalError(null);
      deleteBtn.disabled = true;
      deleteBtn.textContent = "삭제 중...";
      try {
        await apiRequest("DELETE", `${API_GAME_STORAGE}/apps/${encodeURIComponent(app.id)}`);
        closeModal();
        showToast("info", "앱 항목 삭제됨", `${app.name} 항목이 런처 목록에서 제거되었습니다.`);
        await refreshAll({ silent: true });
      } catch (err) {
        deleteBtn.disabled = false;
        deleteBtn.textContent = "목록에서 삭제";
        setModalError(formatApiError(err));
      }
    });

    openModal({
      title: "앱 항목 삭제",
      badgeText: "설정 변경",
      bodyNodes: [
        el("div", {
          className: "notice-box notice-box--info",
          text: "Mac Control 런처 목록에서만 제거됩니다. 디스크의 .app 파일과 게임 데이터 폴더는 삭제되지 않습니다.",
        }),
        el(
          "div",
          { className: "detail-list" },
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: "앱 이름" }),
            el("span", { className: "detail-val", text: app.name })
          ),
          el(
            "div",
            { className: "detail-row" },
            el("span", { className: "detail-key", text: ".app 경로" }),
            el("span", { className: "detail-val detail-val--mono", text: app.app_path })
          )
        ),
      ],
      footerNodes: [cancelBtn, deleteBtn],
    });
  }

  // ---------------------------------------------------------------------------
  // Action: Cleanup Confirmation Modal (MANDATORY Preview -> Confirm -> run)
  // ---------------------------------------------------------------------------
  function openCleanupConfirmModal() {
    const cleanable = getCleanableTargets();
    const selectedTargets = cleanable.filter((t) => state.selectedCleanupIds.has(t.id));
    if (selectedTargets.length === 0) return;

    const totalFiles = selectedTargets.reduce((sum, t) => sum + (t.file_count || 0), 0);
    const totalBytes = selectedTargets.reduce((sum, t) => sum + (t.size_bytes || 0), 0);

    let isRunning = false;
    const confirmBtn = el("button", { type: "button", className: "btn btn--danger", text: "확인 후 정리 실행" });
    const cancelBtn = el(
      "button",
      {
        type: "button",
        className: "btn btn--secondary",
        onClick: () => {
          if (!isRunning) closeModal();
        },
      },
      "취소"
    );

    const targetListItems = selectedTargets.map((target) =>
      el(
        "li",
        { className: "preview-item" },
        el(
          "div",
          { className: "preview-item-top" },
          el("strong", { text: target.name }),
          el("span", {
            className: "badge badge--warning",
            text: `${target.file_count}개 파일 · ${formatBytes(target.size_bytes)}`,
          })
        ),
        target.description ? el("span", { className: "checkbox-sub", text: target.description }) : null,
        el("div", { className: "preview-mono", text: target.path })
      )
    );

    confirmBtn.addEventListener("click", async () => {
      if (isRunning) return;
      isRunning = true;
      setModalLocked(true);
      setModalError(null);
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      confirmBtn.textContent = "정리 실행 중...";

      try {
        const res = await apiRequest("POST", `${API_GAME_STORAGE}/cleanup/run`, {
          confirm: true,
          target_ids: selectedTargets.map((t) => t.id),
        });

        const errors = (res.results || []).flatMap((r) => r.errors || []);
        state.selectedCleanupIds.clear();
        closeModal({ force: true });

        if (errors.length > 0) {
          showToast(
            "warning",
            "임시 파일 정리 부분 완료",
            `${res.total_deleted_files}개 파일 삭제 (${formatBytes(res.total_freed_bytes)} 확보), 일부 오류 ${errors.length}건 발생`,
            6500
          );
        } else {
          showToast(
            "success",
            "임시 파일 정리 완료",
            `${res.total_deleted_files}개 파일 삭제 · ${formatBytes(res.total_freed_bytes)} 공간 확보`,
            6000
          );
        }

        await refreshAll({ silent: true });
      } catch (err) {
        isRunning = false;
        setModalLocked(false);
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        confirmBtn.textContent = "확인 후 정리 실행";
        setModalError(formatApiError(err));
      }
    });

    openModal({
      title: "임시 파일 정리 최종 확인",
      badgeText: "삭제 확인",
      badgeDanger: true,
      bodyNodes: [
        el("div", {
          className: "notice-box notice-box--danger",
          text: `선택한 ${selectedTargets.length}개 허용 대상 내부의 임시·캐시 파일 ${totalFiles}개 (약 ${formatBytes(totalBytes)})가 영구 삭제됩니다. 삭제된 파일은 복구할 수 없습니다.`,
        }),
        el("div", {
          className: "notice-box notice-box--info",
          text: "영향 안내: 폴더 자체와 게임 본체·세이브 데이터는 삭제되지 않으며, 심볼릭 링크 대상 외부 파일도 건드리지 않습니다. 다음 게임 실행 시 셰이더/런처 캐시가 다시 생성될 수 있습니다.",
        }),
        el(
          "div",
          null,
          el("h4", { className: "modal-section-title", text: "삭제 대상 목록" }),
          el("ul", { className: "preview-list" }, ...targetListItems)
        ),
      ],
      footerNodes: [cancelBtn, confirmBtn],
    });
  }

  // ---------------------------------------------------------------------------
  // Data fetching & full refresh
  // ---------------------------------------------------------------------------
  async function refreshCleanupOnly() {
    dom.btnRefreshCleanup.disabled = true;
    try {
      state.cleanupPreview = await apiRequest("GET", `${API_GAME_STORAGE}/cleanup/preview`);
      renderCleanupPreview();
    } catch (err) {
      showToast("error", "정리 미리보기 갱신 실패", formatApiError(err));
    } finally {
      dom.btnRefreshCleanup.disabled = false;
    }
  }

  async function refreshAll({ silent } = { silent: false }) {
    if (state.isRefreshing) return;
    state.isRefreshing = true;
    dom.btnManualRefresh.classList.add("is-spinning");
    dom.btnManualRefresh.disabled = true;

    try {
      const health = await apiRequest("GET", API_HEALTH);
      state.health = health;

      if (health.version) {
        dom.serverVersion.textContent = `v${health.version}`;
        dom.serverVersion.hidden = false;
      }

      setConnectionStatus("online", "서버 연결됨");
      setGlobalBanner(null);
      renderModuleTabs();

      const enabled = Array.isArray(health.enabled_modules) ? health.enabled_modules : [];
      const moduleJobs = [];

      if (enabled.includes("game_storage")) {
        moduleJobs.push(
          Promise.all([
            apiRequest("GET", `${API_GAME_STORAGE}/overview`),
            apiRequest("GET", `${API_GAME_STORAGE}/cleanup/preview`),
          ])
            .then(([overview, cleanupPreview]) => {
              state.overview = overview;
              state.cleanupPreview = cleanupPreview;
              renderSummary();
              renderVolumes();
              renderApps();
              renderProcesses();
              renderCleanupPreview();
            })
            .catch((modErr) => {
              if (!silent && state.activeTab === "game_storage") {
                showToast("error", "게임 · SD카드 갱신 실패", formatApiError(modErr));
              }
            })
        );
      }

      if (enabled.includes("system_ai")) {
        moduleJobs.push(
          apiRequest("GET", `${API_SYSTEM_AI}/overview`)
            .then((sysAiData) => {
              state.systemAiOverview = sysAiData;
              state.systemAiError = null;
              renderSystemAiPanel();
            })
            .catch((modErr) => {
              state.systemAiError = formatApiError(modErr);
              renderSystemAiPanel();
              if (!silent && state.activeTab === "system_ai") {
                showToast("error", "시스템 · 로컬 AI 갱신 실패", state.systemAiError);
              }
            })
        );
      }

      await Promise.all(moduleJobs);

      state.lastUpdatedAt = new Date();
      dom.lastUpdated.textContent = `마지막 업데이트 ${formatTime(state.lastUpdatedAt)}`;
    } catch (err) {
      setConnectionStatus("offline", "연결 끊김");
      const msg = formatApiError(err);
      setGlobalBanner(`서버와 통신할 수 없습니다: ${msg}`, err.status === 503 ? "warn" : "error");
      if (!silent) {
        showToast("error", "새로고침 실패", msg);
      }
    } finally {
      state.isRefreshing = false;
      dom.btnManualRefresh.classList.remove("is-spinning");
      dom.btnManualRefresh.disabled = false;
    }
  }

  // ---------------------------------------------------------------------------
  // Event wiring & initialization
  // ---------------------------------------------------------------------------
  function bindDom() {
    dom.serverVersion = document.getElementById("server-version");
    dom.connectionPill = document.getElementById("connection-pill");
    dom.connectionLabel = document.getElementById("connection-label");
    dom.btnAutoRefresh = document.getElementById("btn-auto-refresh");
    dom.autoRefreshLabel = document.getElementById("auto-refresh-label");
    dom.btnManualRefresh = document.getElementById("btn-manual-refresh");
    dom.moduleTabs = document.getElementById("module-tabs");
    dom.lastUpdated = document.getElementById("last-updated");
    dom.globalBanner = document.getElementById("global-banner");

    dom.panelGameStorage = document.getElementById("panel-game-storage");
    dom.panelSystemAi = document.getElementById("panel-system-ai");
    dom.panelModuleUnavailable = document.getElementById("panel-module-unavailable");

    dom.systemAiErrorBanner = document.getElementById("system-ai-error-banner");
    dom.kpiSysMem = document.getElementById("kpi-sys-mem");
    dom.kpiSysMemSub = document.getElementById("kpi-sys-mem-sub");
    dom.kpiLmsServer = document.getElementById("kpi-lms-server");
    dom.kpiLmsServerSub = document.getElementById("kpi-lms-server-sub");
    dom.kpiLmsModels = document.getElementById("kpi-lms-models");
    dom.kpiLmsModelsSub = document.getElementById("kpi-lms-models-sub");
    dom.kpiSysUptime = document.getElementById("kpi-sys-uptime");
    dom.kpiSysUptimeSub = document.getElementById("kpi-sys-uptime-sub");
    dom.systemChipBadge = document.getElementById("system-chip-badge");
    dom.systemHostnameHint = document.getElementById("system-hostname-hint");
    dom.systemStatusContainer = document.getElementById("system-status-container");
    dom.lmsStatusBadge = document.getElementById("lms-status-badge");
    dom.lmsControlContainer = document.getElementById("lms-control-container");
    dom.loadedModelsCountBadge = document.getElementById("loaded-models-count-badge");
    dom.btnUnloadAllModels = document.getElementById("btn-unload-all-models");
    dom.loadedModelsContainer = document.getElementById("loaded-models-container");
    dom.installedModelsCountBadge = document.getElementById("installed-models-count-badge");
    dom.installedModelsContainer = document.getElementById("installed-models-container");

    dom.unavailableBadge = document.getElementById("unavailable-badge");
    dom.unavailableTitle = document.getElementById("unavailable-title");
    dom.unavailableDesc = document.getElementById("unavailable-desc");

    dom.kpiVolumes = document.getElementById("kpi-volumes");
    dom.kpiVolumesSub = document.getElementById("kpi-volumes-sub");
    dom.kpiApps = document.getElementById("kpi-apps");
    dom.kpiAppsSub = document.getElementById("kpi-apps-sub");
    dom.kpiProcesses = document.getElementById("kpi-processes");
    dom.kpiProcessesSub = document.getElementById("kpi-processes-sub");
    dom.kpiGameData = document.getElementById("kpi-game-data");
    dom.kpiGameDataSub = document.getElementById("kpi-game-data-sub");

    dom.volumesCountBadge = document.getElementById("volumes-count-badge");
    dom.volumesContainer = document.getElementById("volumes-container");
    dom.btnAddVolume = document.getElementById("btn-add-volume");

    dom.appsCountBadge = document.getElementById("apps-count-badge");
    dom.appsContainer = document.getElementById("apps-container");
    dom.btnAddApp = document.getElementById("btn-add-app");

    dom.processesCountBadge = document.getElementById("processes-count-badge");
    dom.processesContainer = document.getElementById("processes-container");

    dom.cleanupTotalBadge = document.getElementById("cleanup-total-badge");
    dom.cleanupContainer = document.getElementById("cleanup-container");
    dom.cleanupFooter = document.getElementById("cleanup-footer");
    dom.cleanupSelectionSummary = document.getElementById("cleanup-selection-summary");
    dom.btnRefreshCleanup = document.getElementById("btn-refresh-cleanup");
    dom.btnToggleCleanupAll = document.getElementById("btn-toggle-cleanup-all");
    dom.btnRunCleanup = document.getElementById("btn-run-cleanup");

    dom.modalBackdrop = document.getElementById("modal-backdrop");
    dom.modalDialog = document.getElementById("modal-dialog");
    dom.modalBadge = document.getElementById("modal-badge");
    dom.modalTitle = document.getElementById("modal-title");
    dom.modalBody = document.getElementById("modal-body");
    dom.modalError = document.getElementById("modal-error");
    dom.modalFooter = document.getElementById("modal-footer");
    dom.modalCloseBtn = document.getElementById("modal-close-btn");

    dom.toastContainer = document.getElementById("toast-container");
  }

  function bindEvents() {
    dom.btnManualRefresh.addEventListener("click", () => {
      refreshAll({ silent: false });
    });

    dom.btnAutoRefresh.addEventListener("click", () => {
      state.autoRefresh = !state.autoRefresh;
      updateAutoRefreshButton();
      startAutoRefreshLoop();
      showToast(
        "info",
        state.autoRefresh ? "자동 새로고침 켜짐" : "자동 새로고침 꺼짐",
        state.autoRefresh ? "10초마다 최신 상태를 자동으로 갱신합니다." : "수동 새로고침 버튼을 눌러 갱신할 수 있습니다.",
        2600
      );
    });

    dom.btnAddVolume.addEventListener("click", openAddVolumeModal);
    dom.btnAddApp.addEventListener("click", openAddAppModal);
    dom.btnRefreshCleanup.addEventListener("click", refreshCleanupOnly);

    dom.btnToggleCleanupAll.addEventListener("click", () => {
      const cleanable = getCleanableTargets();
      if (cleanable.length === 0) return;
      const allSelected = cleanable.every((t) => state.selectedCleanupIds.has(t.id));
      state.selectedCleanupIds.clear();
      if (!allSelected) {
        for (const t of cleanable) state.selectedCleanupIds.add(t.id);
      }
      renderCleanupPreview();
    });

    dom.btnRunCleanup.addEventListener("click", openCleanupConfirmModal);
    dom.btnUnloadAllModels.addEventListener("click", handleUnloadAllModels);

    dom.modalCloseBtn.addEventListener("click", () => closeModal());
    dom.modalBackdrop.addEventListener("click", (event) => {
      if (event.target === dom.modalBackdrop) closeModal();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && state.modalOpen) {
        closeModal();
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.autoRefresh && !state.modalOpen) {
        refreshAll({ silent: true });
      }
    });
  }

  function init() {
    bindDom();
    bindEvents();
    updateAutoRefreshButton();
    renderModuleTabs();
    refreshAll({ silent: false });
    startAutoRefreshLoop();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
