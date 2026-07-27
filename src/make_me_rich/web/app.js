const elements = {
  environment: document.querySelector("#environment"),
  statusDot: document.querySelector("#status-dot"),
  statusLabel: document.querySelector("#status-label"),
  capturedAt: document.querySelector("#captured-at"),
  totalValue: document.querySelector("#total-value"),
  totalProfitLoss: document.querySelector("#total-profit-loss"),
  profitRate: document.querySelector("#profit-rate"),
  cashWeight: document.querySelector("#cash-weight"),
  domesticValue: document.querySelector("#domestic-value"),
  overseasValue: document.querySelector("#overseas-value"),
  overseasValueNote: document.querySelector("#overseas-value-note"),
  overseasCurrencyDetails: document.querySelector("#overseas-currency-details"),
  cashPositionNote: document.querySelector("#cash-position-note"),
  allocationChart: document.querySelector("#allocation-chart"),
  allocationLegend: document.querySelector("#allocation-legend"),
  assetTrendChart: document.querySelector("#asset-trend-chart"),
  trendSummary: document.querySelector("#trend-summary"),
  profitLoss: document.querySelector("#profit-loss"),
  overseasProfitLoss: document.querySelector("#overseas-profit-loss"),
  positions: document.querySelector("#positions"),
  emptyState: document.querySelector("#empty-state"),
  history: document.querySelector("#history"),
  historyCount: document.querySelector("#history-count"),
  syncAccount: document.querySelector("#sync-account"),
  syncFeedback: document.querySelector("#sync-feedback"),
  accountActionFeedback: document.querySelector("#account-action-feedback"),
  planWorkflowSteps: document.querySelector("#plan-workflow-steps"),
  riskAppetite: document.querySelector("#risk-appetite"),
  riskPolicyStatus: document.querySelector("#risk-policy-status"),
  riskPolicyControls: document.querySelector("#risk-policy-controls"),
  fixedConstraintList: document.querySelector("#fixed-constraint-list"),
  analysisMeta: document.querySelector("#analysis-meta"),
  analysisDecision: document.querySelector("#analysis-decision"),
  analysisSummary: document.querySelector("#analysis-summary"),
  analysisObservations: document.querySelector("#analysis-observations"),
  analysisRisks: document.querySelector("#analysis-risks"),
  analysisGaps: document.querySelector("#analysis-gaps"),
  proposalCash: document.querySelector("#proposal-cash"),
  proposalAllocations: document.querySelector("#proposal-allocations"),
  aiPlanRequest: document.querySelector("#ai-plan-request"),
  portfolioPlanSelect: document.querySelector("#portfolio-plan-select"),
  approvalStatus: document.querySelector("#approval-status"),
  buildOrderPlan: document.querySelector("#build-order-plan"),
  approvePortfolioChange: document.querySelector("#approve-portfolio-change"),
  orderPlanMeta: document.querySelector("#order-plan-meta"),
  orderPlanStatus: document.querySelector("#order-plan-status"),
  orderPlanBlockers: document.querySelector("#order-plan-blockers"),
  orderPlanOrders: document.querySelector("#order-plan-orders"),
  executionApprovalStatus: document.querySelector("#execution-approval-status"),
  orderHistory: document.querySelector("#order-history"),
  orderCount: document.querySelector("#order-count"),
  reconcileOrders: document.querySelector("#reconcile-orders"),
  orderSyncStatus: document.querySelector("#order-sync-status"),
  analysisHistory: document.querySelector("#analysis-history"),
  analysisHistoryCount: document.querySelector("#analysis-history-count"),
  auditHistory: document.querySelector("#audit-history"),
  auditCount: document.querySelector("#audit-count"),
  riskMeta: document.querySelector("#risk-meta"),
  riskStatus: document.querySelector("#risk-status"),
  riskViolations: document.querySelector("#risk-violations"),
  researchMeta: document.querySelector("#research-meta"),
  researchItems: document.querySelector("#research-items"),
  operationMeta: document.querySelector("#operation-meta"),
  operationStatus: document.querySelector("#operation-status"),
  operationSummary: document.querySelector("#operation-summary"),
  operationHistory: document.querySelector("#operation-history"),
  scheduleSummary: document.querySelector("#schedule-summary"),
  automationEnabled: document.querySelector("#automation-enabled"),
  automationIntervalValue: document.querySelector("#automation-interval-value"),
  automationIntervalUnit: document.querySelector("#automation-interval-unit"),
  automationStatus: document.querySelector("#automation-status"),
  ordersEnabled: document.querySelector("#orders-enabled"),
  orderControlLabel: document.querySelector("#order-control-label"),
};

const number = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });
const money = (value, currency = "KRW") => {
  const amount = number.format(Number(value || 0));
  return currency === "KRW" ? `${amount}원` : `${currency} ${amount}`;
};
function foreignExchangeRequirement(plan) {
  const requirements = (plan?.foreign_funding || [])
    .filter((item) => Number(item.shortfall_amount || 0) > 0)
    .map((item) => {
      const currency = item.currency || "외화";
      const shortfall = number.format(Number(item.shortfall_amount || 0));
      const required = number.format(Number(item.required_amount || 0));
      const available = number.format(Number(item.available_amount || 0));
      return `${currency} ${shortfall} 추가 필요 (주문 필요 ${currency} ${required} · 현재 보유 ${currency} ${available})`;
    });
  return requirements.join(" · ") || "필요 외화 금액 확인 필요";
}
const quantity = (value) => `${number.format(Number(value || 0))}주`;
const actionTime = () => new Date().toLocaleTimeString("ko-KR", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const workflowStepOrder = ["ollama", "account", "research", "analysis", "plan"];
const operationWorkflowStage = {
  starting: "ollama",
  starting_ollama: "ollama",
  collecting_snapshot: "account",
  collecting_research: "research",
  enriching_market_data: "research",
  analyzing: "analysis",
  revising_analysis: "analysis",
  waiting_ai_retry: "analysis",
  risk_checking: "plan",
  approving_orders: "plan",
  submitting_orders: "plan",
  completed: "plan",
};
const showAccountAction = (message, state = "", workflowStage = "") => {
  elements.accountActionFeedback.textContent = message;
  elements.accountActionFeedback.dataset.state = state;
  elements.planWorkflowSteps.hidden = !workflowStage;
  const activeIndex = workflowStepOrder.indexOf(workflowStage);
  for (const item of elements.planWorkflowSteps.children) {
    const index = workflowStepOrder.indexOf(item.dataset.step);
    item.className = index < activeIndex || (state === "success" && index === activeIndex)
      ? "completed"
      : index === activeIndex
        ? state === "error" ? "error" : "active"
        : "";
  }
};
const showSyncFeedback = (message, state = "") => {
  elements.syncFeedback.textContent = message;
  elements.syncFeedback.dataset.state = state;
};
const friendlyOperationError = (error) => {
  const message = String(error || "");
  if (message.includes("초당 거래건수") || message.includes("KIS 요청이 몰려")) {
    return "KIS 조회가 지연됐어요. 잠시 뒤 다시 시도해 주세요.";
  }
  if (message.includes("WinError") || message.includes("Failed to fetch")) {
    return "서비스 연결이 잠시 지연됐어요. 자동으로 다시 확인하고 있습니다.";
  }
  if (message.includes("Ollama") && (message.includes("제한 시간") || message.includes("timed out"))) {
    return "AI 응답이 제한 시간을 넘겼어요. 자동 재시도를 모두 마쳤지만 응답이 없어 종료했습니다.";
  }
  if (message.includes("TimeoutError") || message.includes("timed out")) {
    return "응답이 제한 시간을 넘겨 작업을 종료했어요. 다시 실행해 주세요.";
  }
  if (message.includes("KIS API HTTP 5") || message.includes("Gateway")) {
    return "KIS 서버가 잠시 혼잡해 여러 번 재시도했지만 완료하지 못했어요.";
  }
  if (message.includes("허용된 투자 후보가 아닌 제안")) {
    return "AI가 후보 목록 밖의 종목을 계속 제안해 이번 계획을 멈췄어요. 다시 누르면 계좌 정보는 그대로 두고 AI만 다시 요청합니다.";
  }
  if (
    message.includes("목표 포트폴리오가 비어 있습니다")
    || message.includes("새 주문 계획에 사용할 목표 포트폴리오가 없습니다")
  ) {
    return "AI가 기본 설정으로도 실행 가능한 포트폴리오를 만들지 못했어요. 계좌 정보는 유지되며 다시 실행하면 AI 분석부터 재시도합니다.";
  }
  return message || "작업을 완료하지 못했어요. 잠시 뒤 다시 시도해 주세요.";
};
let chartSnapshot = null;
let chartHistory = [];
let operationPollTimer = null;
let planWorkflowRequested = false;
let planWorkflowRetryCount = 0;
let riskPolicyValues = {};
let riskPolicyAppetite = "default";
let riskPolicySaveTimer = null;
let selectedPortfolioAnalysisId = null;
let newestPortfolioAnalysisId = null;
const riskPolicyFields = [
  { key: "max_position_weight", label: "한 종목 최대", type: "ratio", min: 0, max: 100, step: 0.5, unit: "%" },
  { key: "max_country_weight", label: "한 국가 최대", type: "ratio", min: 0, max: 100, step: 1, unit: "%" },
  { key: "max_currency_weight", label: "한 통화 최대", type: "ratio", min: 0, max: 100, step: 1, unit: "%" },
  { key: "min_cash_weight", label: "최소 현금", type: "ratio", min: 0, max: 100, step: 0.5, unit: "%" },
  { key: "max_daily_turnover", label: "하루 주문금액/총자산 한도", type: "ratio", min: 0, max: 100, step: 1, unit: "%" },
  { key: "max_orders_per_trading_day", label: "하루 주문 수", type: "integer", min: 0, step: 1, unit: "건" },
  { key: "max_quote_age_minutes", label: "시세 최대 나이", type: "integer", min: 1, step: 1, unit: "분" },
];
const riskPolicyToggles = [
  { key: "require_fresh_quote", label: "최신 시세 필수" },
  { key: "require_source_attribution", label: "제안 근거 출처 필수" },
];

function prepareCanvas(canvas) {
  const bounds = canvas.getBoundingClientRect();
  if (!bounds.width || !bounds.height) return null;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(bounds.width * ratio);
  canvas.height = Math.round(bounds.height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, bounds.width, bounds.height);
  return { context, width: bounds.width, height: bounds.height };
}

function allocationItems(snapshot) {
  if (!snapshot) return [];
  const reportedTotal = Number(snapshot.total_evaluation_amount || 0);
  const items = [];
  let positionTotal = 0;
  let hasUnpricedPosition = false;
  for (const position of snapshot.positions || []) {
    if (Number(position.hldg_qty || 0) === 0) continue;
    const overseas = position.scope === "overseas"
      || (position.market && position.market !== "KRX" && position.currency !== "KRW");
    const value = Number(
      overseas ? position.krw_evaluation_amount : position.evlu_amt
    );
    if (!Number.isFinite(value) || value <= 0) {
      hasUnpricedPosition = true;
      continue;
    }
    const name = position.prdt_name || position.pdno || "보유 종목";
    const code = position.pdno && position.prdt_name && position.pdno !== position.prdt_name
      ? ` (${position.pdno})`
      : "";
    items.push({ label: `${name}${code}`, value });
    positionTotal += value;
  }
  const storedCash = Number(snapshot.cash_evaluation_amount || 0);
  const calculatedCash = reportedTotal - positionTotal;
  const cash = !hasUnpricedPosition && Number.isFinite(calculatedCash) && calculatedCash >= 0
    ? calculatedCash
    : Math.min(Math.max(0, storedCash), Math.max(0, calculatedCash));
  if (Number.isFinite(cash) && cash > 0) {
    items.unshift({ label: "현금·예수금", value: cash });
  }
  const knownTotal = items.reduce((sum, item) => sum + item.value, 0);
  if (Number.isFinite(reportedTotal) && reportedTotal > knownTotal + 1) {
    items.push({
      label: hasUnpricedPosition ? "평가 미확인 자산" : "기타 자산",
      value: reportedTotal - knownTotal,
    });
  }
  return items;
}

function renderAllocationChart(snapshot) {
  const prepared = prepareCanvas(elements.allocationChart);
  elements.allocationLegend.replaceChildren();
  if (!prepared || !snapshot) return;
  const { context, width, height } = prepared;
  const palette = ["#176b45", "#d4a63d", "#267e95", "#8b5a2b", "#6d5a9b", "#bf5a64", "#557d42", "#697785"];
  const values = allocationItems(snapshot).map((item, index) => ({
    ...item,
    color: palette[index % palette.length],
  }));
  const itemTotal = values.reduce((sum, item) => sum + item.value, 0);
  const total = Number(snapshot.total_evaluation_amount || 0) || itemTotal;
  const centerX = width / 2;
  const centerY = height / 2;
  const radius = Math.min(width, height) * 0.34;
  const lineWidth = Math.max(22, radius * 0.36);
  let angle = -Math.PI / 2;
  for (const item of values) {
    const share = total > 0 ? item.value / total : 0;
    if (share > 0) {
      context.beginPath();
      context.arc(centerX, centerY, radius, angle, angle + Math.PI * 2 * share);
      context.strokeStyle = item.color;
      context.lineWidth = lineWidth;
      context.stroke();
      angle += Math.PI * 2 * share;
    }
    const legend = document.createElement("li");
    const swatch = document.createElement("span");
    swatch.className = "chart-swatch";
    swatch.style.backgroundColor = item.color;
    const label = document.createElement("span");
    label.textContent = `${item.label} ${total > 0 ? number.format(share * 100) : 0}%`;
    const value = document.createElement("strong");
    value.textContent = money(item.value);
    legend.append(swatch, label, value);
    elements.allocationLegend.append(legend);
  }
  if (total <= 0) {
    context.beginPath();
    context.arc(centerX, centerY, radius, 0, Math.PI * 2);
    context.strokeStyle = "#d9dfda";
    context.lineWidth = lineWidth;
    context.stroke();
  }
  context.textAlign = "center";
  context.fillStyle = "#66726a";
  context.font = '12px Inter, "Segoe UI", sans-serif';
  context.fillText("총 자산", centerX, centerY - 5);
  context.fillStyle = "#17211b";
  context.font = `700 ${width < 300 ? 14 : 17}px Inter, "Segoe UI", sans-serif`;
  context.fillText(money(total), centerX, centerY + 18);
  elements.allocationChart.setAttribute(
    "aria-label",
    values.length
      ? values.map((item) => `${item.label} ${money(item.value)}`).join(", ")
      : "자산 구성 데이터가 없습니다.",
  );
}

function renderTrendChart(history) {
  const prepared = prepareCanvas(elements.assetTrendChart);
  if (!prepared) return;
  const { context, width, height } = prepared;
  const points = [...history].reverse().map((item) => ({
    time: new Date(item.captured_at),
    value: Number(item.total_evaluation_amount || 0),
  }));
  if (points.length === 0) {
    elements.trendSummary.textContent = "수집 이력 없음";
    return;
  }
  const values = points.map((item) => item.value);
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const isFlat = maximum === minimum;
  const range = maximum - minimum || Math.max(maximum * 0.01, 1);
  const padding = { top: 20, right: 12, bottom: 28, left: 12 };
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const x = (index) => padding.left + (points.length === 1 ? plotWidth / 2 : plotWidth * index / (points.length - 1));
  const y = (value) => isFlat
    ? padding.top + plotHeight / 2
    : padding.top + plotHeight - ((value - minimum) / range) * plotHeight;
  context.strokeStyle = "#e4e9e5";
  context.lineWidth = 1;
  for (let index = 0; index < 3; index += 1) {
    const gridY = padding.top + plotHeight * index / 2;
    context.beginPath();
    context.moveTo(padding.left, gridY);
    context.lineTo(width - padding.right, gridY);
    context.stroke();
  }
  context.beginPath();
  points.forEach((point, index) => {
    if (index === 0) context.moveTo(x(index), y(point.value));
    else context.lineTo(x(index), y(point.value));
  });
  context.strokeStyle = "#176b45";
  context.lineWidth = 2.5;
  context.stroke();
  for (const [index, point] of points.entries()) {
    context.beginPath();
    context.arc(x(index), y(point.value), 3, 0, Math.PI * 2);
    context.fillStyle = "#ffffff";
    context.fill();
    context.strokeStyle = "#176b45";
    context.lineWidth = 2;
    context.stroke();
  }
  context.fillStyle = "#66726a";
  context.font = '11px Inter, "Segoe UI", sans-serif';
  context.textAlign = "left";
  context.fillText(points[0].time.toLocaleDateString("ko-KR"), padding.left, height - 7);
  context.textAlign = "right";
  context.fillText(points.at(-1).time.toLocaleDateString("ko-KR"), width - padding.right, height - 7);
  const change = points.at(-1).value - points[0].value;
  elements.trendSummary.textContent = `${points.length}회 · ${change >= 0 ? "+" : ""}${money(change)}`;
  elements.assetTrendChart.setAttribute(
    "aria-label",
    `${points[0].time.toLocaleDateString("ko-KR")}부터 ${points.at(-1).time.toLocaleDateString("ko-KR")}까지 총자산 변화 ${money(change)}`,
  );
}

function renderCharts(snapshot, history) {
  chartSnapshot = snapshot;
  chartHistory = history;
  renderAllocationChart(snapshot);
  renderTrendChart(history);
}

function setRiskPolicyStatus(message, state = "") {
  elements.riskPolicyStatus.textContent = message;
  elements.riskPolicyStatus.dataset.state = state;
}

function percentFromRatio(value) {
  return Math.round(Number(value || 0) * 1000) / 10;
}

function ratioFromPercent(value) {
  return Math.round(Number(value || 0) * 10) / 1000;
}

function scheduleRiskPolicySave(values = riskPolicyValues) {
  window.clearTimeout(riskPolicySaveTimer);
  setRiskPolicyStatus("저장 준비 중", "saving");
  riskPolicySaveTimer = window.setTimeout(() => saveRiskPolicy(values), 350);
}

async function saveRiskPolicy(values = riskPolicyValues) {
  setRiskPolicyStatus("저장 중", "saving");
  try {
    const response = await fetch("/api/risk-policy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        investment_appetite: riskPolicyAppetite,
        values,
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계획 변수를 저장하지 못했습니다.");
    riskPolicyValues = result.values || {};
    renderRiskPolicy(result);
    setRiskPolicyStatus(`저장됨 · ${actionTime()}`, "saved");
    return true;
  } catch (error) {
    setRiskPolicyStatus(friendlyOperationError(error.message), "error");
    return false;
  }
}

function renderRiskPolicy(policy) {
  const values = policy?.values || {};
  riskPolicyAppetite = policy?.investment_appetite || "default";
  riskPolicyValues = { ...riskPolicyValues, ...values };
  elements.riskAppetite.replaceChildren();
  for (const option of policy?.investment_appetite_options || []) {
    const item = document.createElement("option");
    item.value = option.value;
    item.textContent = option.label;
    item.selected = option.value === riskPolicyAppetite;
    elements.riskAppetite.append(item);
  }
  elements.riskPolicyControls.replaceChildren();
  for (const field of riskPolicyFields) {
    const value = field.type === "ratio"
      ? percentFromRatio(riskPolicyValues[field.key])
      : Number(riskPolicyValues[field.key] || 0);
    const row = document.createElement("div");
    row.className = "risk-policy-control";

    const label = document.createElement("label");
    label.htmlFor = `risk-policy-${field.key}`;
    label.textContent = field.label;

    const range = field.type === "ratio" ? document.createElement("input") : null;
    if (range) {
      range.id = `risk-policy-${field.key}`;
      range.type = "range";
      range.min = String(field.min);
      range.max = String(field.max);
      range.step = String(field.step);
      range.value = String(value);
    } else {
      row.classList.add("integer");
    }

    const numberWrap = document.createElement("div");
    numberWrap.className = "percent-input";
    const input = document.createElement("input");
    input.type = "number";
    if (!range) input.id = `risk-policy-${field.key}`;
    input.min = String(field.min);
    if (field.max !== undefined) input.max = String(field.max);
    input.step = String(field.step);
    input.value = String(value);
    const suffix = document.createElement("span");
    suffix.textContent = field.unit;
    numberWrap.append(input, suffix);

    const update = (rawValue) => {
      const minimum = Math.max(field.min, Number(rawValue || 0));
      const numeric = field.max === undefined ? minimum : Math.min(field.max, minimum);
      if (range) range.value = String(numeric);
      input.value = String(numeric);
      riskPolicyValues[field.key] = field.type === "ratio"
        ? ratioFromPercent(numeric)
        : Math.round(numeric);
      scheduleRiskPolicySave();
    };
    if (range) range.addEventListener("input", () => update(range.value));
    input.addEventListener("change", () => update(input.value));
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") input.blur();
    });

    row.append(label);
    if (range) row.append(range);
    row.append(numberWrap);
    elements.riskPolicyControls.append(row);
  }
  for (const field of riskPolicyToggles) {
    const label = document.createElement("label");
    label.className = "risk-policy-toggle";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = Boolean(riskPolicyValues[field.key]);
    input.addEventListener("change", () => {
      riskPolicyValues[field.key] = input.checked;
      scheduleRiskPolicySave();
    });
    const text = document.createElement("span");
    text.textContent = field.label;
    label.append(input, text);
    elements.riskPolicyControls.append(label);
  }

  elements.fixedConstraintList.replaceChildren();
  for (const constraint of policy?.fixed_constraints || []) {
    const term = document.createElement("dt");
    term.textContent = constraint.label || "조건";
    const detail = document.createElement("dd");
    detail.textContent = constraint.value || "-";
    elements.fixedConstraintList.append(term, detail);
  }
}

function setProfitStyle(element, value) {
  const amount = Number(value || 0);
  element.classList.toggle("positive", amount > 0);
  element.classList.toggle("negative", amount < 0);
}

function createCell(row, content, className = "") {
  const cell = document.createElement("td");
  cell.textContent = content;
  if (className) cell.className = className;
  row.append(cell);
  return cell;
}

function renderPositions(snapshot) {
  elements.positions.replaceChildren();
  const positions = (snapshot?.positions || []).filter((item) => Number(item.hldg_qty || 0) !== 0);
  elements.emptyState.hidden = Boolean(snapshot);

  for (const item of positions) {
    const row = document.createElement("tr");
    const instrumentCell = document.createElement("td");
    const instrument = document.createElement("span");
    instrument.className = "instrument";
    const name = document.createElement("strong");
    name.textContent = item.prdt_name || item.pdno || "-";
    const code = document.createElement("small");
    code.textContent = item.pdno || "";
    instrument.append(name, code);
    instrumentCell.append(instrument);
    row.append(instrumentCell);
    createCell(row, item.market || "KRX");
    createCell(row, quantity(item.hldg_qty));
    createCell(row, money(item.pchs_avg_pric, item.currency));
    createCell(row, money(item.prpr, item.currency));
    const valuation = item.scope === "overseas"
      ? `${money(item.evlu_amt, item.currency)} · ${item.krw_evaluation_amount
        ? money(item.krw_evaluation_amount)
        : "원화 환산 미제공"}`
      : money(item.evlu_amt, item.currency);
    createCell(row, valuation);
    const profitCell = createCell(row, money(item.evlu_pfls_amt, item.currency));
    setProfitStyle(profitCell, item.evlu_pfls_amt);
    const rateCell = createCell(row, `${number.format(Number(item.evlu_pfls_rt || 0))}%`);
    setProfitStyle(rateCell, item.evlu_pfls_rt);
    elements.positions.append(row);
  }

  if (snapshot && positions.length === 0) {
    const row = document.createElement("tr");
    createCell(row, "현금 및 예수금");
    createCell(row, "원화 환산");
    createCell(row, "-");
    createCell(row, "-");
    createCell(row, "-");
    createCell(row, money(snapshot.cash_evaluation_amount));
    createCell(row, "-");
    createCell(row, `${number.format(Number(snapshot.cash_weight) * 100)}% 비중`);
    elements.positions.append(row);
  }
}

function renderHistory(history) {
  elements.history.replaceChildren();
  elements.historyCount.textContent = `${history.length}건`;
  for (const snapshot of history) {
    const item = document.createElement("li");
    const values = [
      new Date(snapshot.captured_at).toLocaleString("ko-KR"),
      `${snapshot.position_count}종목`,
      money(snapshot.total_evaluation_amount),
      money(snapshot.evaluation_profit_loss),
    ];
    for (const value of values) {
      const span = document.createElement("span");
      span.textContent = value;
      item.append(span);
    }
    setProfitStyle(item.lastElementChild, snapshot.evaluation_profit_loss);
    elements.history.append(item);
  }
}

function renderSnapshot(snapshot) {
  if (!snapshot) {
    elements.environment.textContent = "NO DATA";
    elements.statusLabel.textContent = "스냅샷 없음";
    elements.capturedAt.textContent = "KIS 잔고를 한 번 저장하면 여기에 표시됩니다.";
    elements.totalValue.textContent = "-";
    elements.totalProfitLoss.textContent = "-";
    elements.profitRate.textContent = "-";
    elements.cashWeight.textContent = "-";
    elements.domesticValue.textContent = "-";
    elements.overseasValue.textContent = "-";
    elements.overseasValueNote.textContent = "";
    elements.overseasCurrencyDetails.replaceChildren();
    elements.cashPositionNote.textContent = "";
    elements.profitLoss.textContent = "-";
    elements.overseasProfitLoss.textContent = "-";
    renderPositions(null);
    return;
  }

  elements.statusDot.className = "status-dot ready";
  elements.environment.textContent = snapshot.environment === "paper" ? "모의" : "실전";
  elements.statusLabel.textContent = "정상";
  elements.capturedAt.textContent = `최근 수집 ${new Date(snapshot.captured_at).toLocaleString("ko-KR")}`;
  elements.totalValue.textContent = money(snapshot.total_evaluation_amount);
  const totalValue = Number(snapshot.total_evaluation_amount || 0);
  const totalProfit = Number(snapshot.evaluation_profit_loss || 0);
  const estimatedPrincipal = totalValue - totalProfit;
  const profitRate = estimatedPrincipal > 0 ? totalProfit / estimatedPrincipal * 100 : 0;
  elements.totalProfitLoss.textContent = money(totalProfit);
  elements.profitRate.textContent = `${number.format(profitRate)}%`;
  setProfitStyle(elements.totalProfitLoss, totalProfit);
  setProfitStyle(elements.profitRate, profitRate);
  elements.cashWeight.textContent = snapshot.cash_weight === null
    ? "산출 대기"
    : `${number.format(Number(snapshot.cash_weight) * 100)}%`;
  elements.cashPositionNote.textContent = snapshot.position_count === 0
    ? "보유주식 0 · 현금성 배분"
    : snapshot.cash_evaluation_amount === null
      ? `${snapshot.position_count}종목 · 현금 확인 중`
      : `${snapshot.position_count}종목 · 현금 ${money(snapshot.cash_evaluation_amount)}`;
  elements.domesticValue.textContent = money(snapshot.domestic_evaluation_amount);
  elements.overseasValue.textContent = money(snapshot.overseas_evaluation_amount);
  elements.overseasCurrencyDetails.replaceChildren();
  for (const detail of snapshot.overseas_currencies || []) {
    const item = document.createElement("li");
    const label = document.createElement("span");
    label.textContent = `${detail.name || detail.currency} 현금`;
    const value = document.createElement("strong");
    value.textContent = `${money(detail.amount, detail.currency)} · ${money(detail.krw_amount)}`;
    item.append(label, value);
    elements.overseasCurrencyDetails.append(item);
  }
  for (const position of snapshot.positions.filter((item) => (
    item.scope === "overseas" && Number(item.hldg_qty || 0) !== 0
  ))) {
    const item = document.createElement("li");
    const label = document.createElement("span");
    label.textContent = position.prdt_name || position.pdno || "해외 종목";
    const value = document.createElement("strong");
    const krwValue = position.krw_evaluation_amount
      ? ` · ${money(position.krw_evaluation_amount)}`
      : "";
    value.textContent = `${quantity(position.hldg_qty)} · ${money(position.evlu_amt, position.currency)}${krwValue}`;
    item.append(label, value);
    elements.overseasCurrencyDetails.append(item);
  }
  const overseasPositionCount = snapshot.positions.filter((item) => (
    item.scope === "overseas" && Number(item.hldg_qty || 0) !== 0
  )).length;
  if (snapshot.overseas_data_status === "paper_virtual_buying_power_summary") {
    elements.overseasValueNote.textContent = `KIS 모의 해외 주문한도 합계 ${money(snapshot.overseas_reported_total_amount)} · 실제 잔고와 총자산에서는 제외`;
  } else if (snapshot.overseas_data_status !== "legacy_unverified"
    && overseasPositionCount === 0
    && Number(snapshot.overseas_evaluation_amount || 0) !== 0) {
    elements.overseasValueNote.textContent = "보유종목 0 · 외화 현금 원화 환산 포함";
  } else {
    elements.overseasValueNote.textContent = "";
  }
  if (!elements.overseasCurrencyDetails.children.length) {
    const empty = document.createElement("li");
    empty.className = "asset-empty";
    empty.textContent = "보유 해외자산 없음";
    elements.overseasCurrencyDetails.append(empty);
  }
  elements.profitLoss.textContent = money(snapshot.domestic_profit_loss);
  setProfitStyle(elements.profitLoss, snapshot.domestic_profit_loss);
  const overseasProfit = new Map();
  for (const position of snapshot.positions.filter((item) => item.scope === "overseas")) {
    const currency = position.currency || "USD";
    overseasProfit.set(
      currency,
      (overseasProfit.get(currency) || 0) + Number(position.evlu_pfls_amt || 0),
    );
  }
  const hasKrwOverseasSummary = Number(snapshot.overseas_evaluation_amount || 0) !== 0;
  elements.overseasProfitLoss.textContent = hasKrwOverseasSummary
    ? money(snapshot.overseas_profit_loss)
    : overseasProfit.size
      ? Array.from(overseasProfit, ([currency, amount]) => money(amount, currency)).join(" · ")
      : "보유 없음";
  elements.overseasProfitLoss.classList.remove("positive", "negative");
  const overseasAmounts = hasKrwOverseasSummary
    ? [Number(snapshot.overseas_profit_loss || 0)]
    : Array.from(overseasProfit.values());
  if (overseasAmounts.length && overseasAmounts.every((amount) => amount >= 0)) {
    elements.overseasProfitLoss.classList.add("positive");
  } else if (overseasAmounts.length && overseasAmounts.every((amount) => amount <= 0)) {
    elements.overseasProfitLoss.classList.add("negative");
  }
  renderPositions(snapshot);
}

function renderHealth(health) {
  const states = {
    ready: ["ready", "정상"],
    awaiting_analysis: ["warning", "분석 대기"],
    stale: ["warning", "데이터 오래됨"],
    no_data: ["warning", "데이터 없음"],
  };
  const [className, label] = states[health?.status] || ["error", "상태 오류"];
  elements.statusDot.className = `status-dot ${className}`;
  elements.statusLabel.textContent = label;
}

function renderOperations(latest, history, risk, analysis) {
  const statusLabels = {
    running: "진행 중",
    completed: "완료",
    failed: "실패",
    canceled: "취소됨",
  };
  const statusClasses = {
    running: "review",
    completed: "hold",
    failed: "blocked",
    canceled: "review",
  };
  const commandLabels = {
    monitor: "주문 감시",
    "shadow-run": "AI 주문 계획",
    "automated-run": "자동 운용",
  };
  const completionLabels = {
    monitor: "주문 상태 확인을 마쳤어요.",
    "shadow-run": "AI 분석과 주문 계획 준비를 마쳤어요.",
    "automated-run": "자동 운용 주기를 마쳤어요.",
  };
  const stageLabels = {
    starting: "시작 준비",
    starting_ollama: "Ollama 준비",
    collecting_research: "공식 데이터 수집",
    collecting_snapshot: "계좌 수집",
    reconciling_orders: "체결 대조",
    enriching_market_data: "시세 보강",
    analyzing: "AI 분석",
    revising_analysis: "AI 제안 수정",
    waiting_ai_retry: "AI 응답 다시 요청 중",
    risk_checking: "제안 리스크 검사",
    approving_orders: "자동 승인",
    submitting_orders: "승인 주문 제출",
    completed: "완료",
    canceled: "취소됨",
  };

  elements.operationHistory.replaceChildren();
  if (!latest) {
    elements.operationMeta.textContent = "";
    elements.operationStatus.textContent = "실행 없음";
    elements.operationStatus.className = "decision";
    elements.operationSummary.textContent = "저장된 자동 운용 실행이 없습니다.";
    elements.syncAccount.disabled = false;
    return;
  }

  const running = latest.status === "running";
  elements.syncAccount.disabled = running;
  if (running && !operationPollTimer) {
    operationPollTimer = window.setTimeout(() => {
      operationPollTimer = null;
      loadDashboard();
    }, 2000);
  } else if (!running && operationPollTimer) {
    window.clearTimeout(operationPollTimer);
    operationPollTimer = null;
  }

  elements.operationMeta.textContent = `${commandLabels[latest.command] || latest.command} #${latest.id} · ${new Date(latest.started_at).toLocaleString("ko-KR")}`;
  elements.operationStatus.textContent = statusLabels[latest.status] || latest.status.toUpperCase();
  elements.operationStatus.className = `decision ${statusClasses[latest.status] || ""}`;
  if (latest.status === "canceled") {
    elements.operationSummary.textContent = "사용자가 계획 생성을 취소했습니다. 유효한 계좌와 자료는 다음 생성 때 재사용합니다.";
    if (latest.command === "shadow-run") {
      showAccountAction(
        "계획 생성 취소됨 · 다음 생성 때 유효한 계좌와 자료를 재사용해요",
        "",
        "analysis",
      );
    }
  } else if (latest.status === "failed") {
    const friendlyError = friendlyOperationError(latest.error);
    elements.operationSummary.textContent = `${stageLabels[latest.stage] || latest.stage} 중단 · ${friendlyError}`;
    if (["shadow-run", "automated-run"].includes(latest.command)) {
      showAccountAction(
        `${stageLabels[latest.stage] || latest.stage} 중단 · ${friendlyError}`,
        "error",
        operationWorkflowStage[latest.stage] || "ollama",
      );
    }
  } else if (latest.status === "running") {
    elements.operationSummary.textContent = `${stageLabels[latest.stage] || latest.stage} 단계가 진행 중입니다.`;
    if (["shadow-run", "automated-run"].includes(latest.command)) {
      showAccountAction(
        `새 주문 계획 · ${stageLabels[latest.stage] || latest.stage} 중`,
        "working",
        operationWorkflowStage[latest.stage] || "ollama",
      );
    }
  } else {
    const references = [
      latest.snapshot_id ? `스냅샷 #${latest.snapshot_id}` : null,
      latest.analysis_id ? `분석 #${latest.analysis_id}` : null,
    ].filter(Boolean);
    const completion = completionLabels[latest.command] || "작업을 마쳤어요.";
    const planCommand = ["shadow-run", "automated-run"].includes(latest.command);
    const matchingAnalysis = analysis?.id === latest.analysis_id ? analysis : null;
    const proposalReady = matchingAnalysis?.result?.proposal?.status === "proposed";
    if (planCommand && !proposalReady) {
      const reason = matchingAnalysis?.result?.summary
        || "AI 분석은 끝났지만 실행 가능한 목표 포트폴리오를 만들지 못했어요.";
      elements.operationStatus.textContent = "검토 필요";
      elements.operationStatus.className = "decision review";
      elements.operationSummary.textContent = `주문 계획 미생성 · ${reason}`;
      showAccountAction(
        `주문 계획 미생성 · ${reason}`,
        "error",
        "analysis",
      );
    } else {
      elements.operationSummary.textContent = references.length
        ? `${completion} · ${references.join(" · ")}`
        : completion;
    }
    if (planCommand && proposalReady) {
      const matchingBlockedRisk = risk?.plan?.evaluation_scope === "proposal"
        && risk.plan.analysis_id === latest.analysis_id
        && !risk.passed;
      if (matchingBlockedRisk) {
        const reason = (risk.violations || [])
          .map((item) => item.message)
          .filter(Boolean)
          .join(" · ");
        showAccountAction(
          `주문 계획 중단 · ${reason || "리스크 기준을 통과하지 못했어요."}`,
          "error",
          "plan",
        );
      } else {
        showAccountAction(
          `새 주문 계획 준비 완료 · ${new Date(latest.completed_at).toLocaleTimeString("ko-KR")}`,
          "success",
          "plan",
        );
      }
    }
  }

  for (const operation of history.filter((item) => item.command !== "monitor")) {
    const item = document.createElement("li");
    const started = new Date(operation.started_at);
    const completed = operation.completed_at ? new Date(operation.completed_at) : null;
    const elapsed = completed
      ? `${Math.max(0, Math.round((completed - started) / 1000))}초`
      : "진행 중";
    const command = commandLabels[operation.command] || operation.command;
    const completion = completionLabels[operation.command] || "작업을 마쳤어요.";
    const detail = operation.error
      ? friendlyOperationError(operation.error)
      : operation.status === "completed"
        ? completion
      : [operation.snapshot_id ? `스냅샷 #${operation.snapshot_id}` : null, operation.analysis_id ? `분석 #${operation.analysis_id}` : null]
        .filter(Boolean)
        .join(" · ")
      || stageLabels[operation.stage]
      || operation.stage;
    for (const value of [
      started.toLocaleString("ko-KR"),
      command,
      statusLabels[operation.status] || operation.status.toUpperCase(),
      elapsed,
      detail,
    ]) {
      const span = document.createElement("span");
      span.textContent = value;
      item.append(span);
    }
    item.classList.add(operation.status);
    elements.operationHistory.append(item);
  }
}

function renderSchedule(schedule) {
  const settings = schedule || {};
  const policy = settings.provider_policy || {};
  const automationRuntime = settings.runtime?.status || "not_started";
  const automationRuntimeLabels = {
    running: "백엔드 실행 중",
    stopped: "백엔드 중지",
    unresponsive: "백엔드 응답 없음",
    not_started: "백엔드 시작 전",
  };
  elements.automationEnabled.checked = Boolean(settings.enabled);
  elements.automationEnabled.disabled = policy.automatic_orders_allowed === false;
  elements.automationIntervalValue.value = settings.interval_value || "";
  elements.automationIntervalUnit.value = settings.interval_unit || "hours";
  const next = settings.next_run_at
    ? `다음 ${new Date(settings.next_run_at).toLocaleString("ko-KR")}`
    : "자동 운용 꺼짐";
  elements.scheduleSummary.textContent = `${automationRuntimeLabels[automationRuntime] || automationRuntime} · ${next}`;
  elements.automationStatus.textContent = policy.message || "";
  return;
  const weekdays = schedule.weekdays.length === 5
    && schedule.weekdays.every((value, index) => value === index + 1)
    ? "평일"
    : schedule.weekdays.join(", ");
  const runtimeLabels = {
    running: "실행 중",
    stopped: "중지됨",
    unresponsive: "응답 없음",
    not_started: "시작 안 됨",
  };
  const runtime = schedule.runtime?.status || "not_started";
  const nextRun = schedule.runtime?.next_run_at || schedule.next_run_at;
  elements.scheduleSummary.textContent = `${runtimeLabels[runtime] || runtime} · ${weekdays} ${schedule.times.join(", ")} · 다음 ${new Date(nextRun).toLocaleString("ko-KR")}`;
}

function renderList(container, items, mapItem = (item) => item) {
  container.replaceChildren();
  for (const item of items || []) {
    const row = document.createElement("li");
    row.textContent = mapItem(item);
    container.append(row);
  }
}

function renderAnalysis(analysis) {
  if (!analysis) return;
  const result = analysis.result;
  elements.analysisMeta.textContent = `${analysis.model} · ${new Date(analysis.created_at).toLocaleString("ko-KR")}`;
  elements.analysisDecision.textContent = result.decision === "hold" ? "HOLD · 유지 결정" : "REVIEW · 변경 검토";
  elements.analysisDecision.className = `decision ${result.decision}`;
  elements.analysisSummary.textContent = result.summary;
  renderList(elements.analysisObservations, result.observations, (item) => `${item.title}: ${item.detail}`);
  renderList(elements.analysisRisks, result.risks);
  renderList(elements.analysisGaps, result.data_gaps);
  renderProposal(result.proposal, result.decision);
}

function renderProposal(proposal, decision) {
  elements.proposalAllocations.replaceChildren();
  if (!proposal || proposal.status !== "proposed") {
    elements.proposalCash.textContent = "현재 배분 유지";
    const empty = document.createElement("li");
    empty.className = "proposal-empty";
    empty.textContent = decision === "hold"
      ? "HOLD 결정이 완료되었습니다. 현재 배분을 유지하며 실행할 주문은 없습니다."
      : "변경 검토 결정이 기록됐지만 실행할 목표 수량 제안은 없습니다.";
    elements.proposalAllocations.append(empty);
    return;
  }
  elements.proposalCash.textContent = "정수 수량 기준 포트폴리오";
  for (const allocation of proposal.allocations) {
    const item = document.createElement("li");
    const instrument = document.createElement("strong");
    instrument.textContent = allocation.symbol;
    const market = document.createElement("span");
    market.textContent = `${allocation.market} · ${allocation.currency}`;
    const target = document.createElement("strong");
    target.textContent = Number.isInteger(allocation.target_quantity)
      ? `${quantity(allocation.target_quantity)} 목표`
      : `${number.format(Number(allocation.target_weight) * 100)}% · 이전 형식`;
    const priceTolerance = document.createElement("span");
    priceTolerance.textContent = Number.isFinite(Number(allocation.max_price_deviation_rate))
      ? `주당 가격 변동 허용 ±${number.format(Number(allocation.max_price_deviation_rate) * 100)}%`
      : "허용 가격 범위 없음";
    const rationale = document.createElement("span");
    rationale.textContent = allocation.rationale;
    const sources = document.createElement("span");
    sources.className = "proposal-sources";
    for (const [index, url] of allocation.source_urls.entries()) {
      const link = document.createElement("a");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = `근거 ${index + 1}`;
      sources.append(link);
    }
    item.append(instrument, market, target, priceTolerance, rationale, sources);
    elements.proposalAllocations.append(item);
  }
}

function isPlanContextStale(analysis, snapshot) {
  if (!analysis || !snapshot || analysis.snapshot_id !== snapshot.id) return true;
  const capturedAt = Date.parse(snapshot.captured_at);
  return !Number.isFinite(capturedAt) || Date.now() - capturedAt > 30 * 60 * 1000;
}

function portfolioPlanLabel(option, orders, latestAnalysisId) {
  const analysis = option?.analysis;
  const orderPlan = option?.order_plan;
  const executionApproval = option?.execution_approval;
  const planOrders = orderPlan
    ? orders.filter((order) => order.order_plan_id === orderPlan.id)
    : [];
  const waiting = planOrders.filter((order) => order.state === "RISK_APPROVED").length;
  const active = planOrders.filter((order) =>
    ["SUBMITTING", "SUBMITTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED", "UNKNOWN"].includes(order.state)
  ).length;
  const filled = planOrders.filter((order) => order.state === "FILLED").length;
  const canceled = planOrders.filter((order) =>
    ["CANCELED", "EXPIRED"].includes(order.state)
  ).length;
  let status = "분석 결과";
  if (executionApproval && waiting) status = `승인됨 · 정규장 대기 ${waiting}건`;
  else if (executionApproval && active) status = `승인됨 · 진행 중 ${active}건`;
  else if (executionApproval && filled) status = `승인됨 · 체결 ${filled}건`;
  else if (executionApproval && canceled) status = `이전 승인 · 취소 ${canceled}건`;
  else if (executionApproval) status = "이전 승인 계획";
  else if (option?.proposal_approval) status = "승인 저장됨";
  else if (analysis?.id === latestAnalysisId) status = "새 계획 · 미승인";
  else status = "이전 미승인 계획";
  const createdAt = analysis?.created_at
    ? new Date(analysis.created_at).toLocaleString("ko-KR")
    : "";
  return `계획 #${analysis?.id} · ${status}${createdAt ? ` · ${createdAt}` : ""}`;
}

function selectPortfolioPlan(options, latestAnalysis, orders) {
  const latestId = Number(latestAnalysis?.id || 0) || null;
  if (latestId && latestId !== newestPortfolioAnalysisId) {
    selectedPortfolioAnalysisId = latestId;
    newestPortfolioAnalysisId = latestId;
  }
  if (!options.some((option) => option.analysis?.id === selectedPortfolioAnalysisId)) {
    selectedPortfolioAnalysisId = options[0]?.analysis?.id || latestId;
  }
  elements.portfolioPlanSelect.replaceChildren();
  if (!options.length) {
    const empty = document.createElement("option");
    empty.textContent = "승인 가능한 계획 없음 · 새 계획 생성 필요";
    elements.portfolioPlanSelect.append(empty);
  }
  for (const option of options) {
    const item = document.createElement("option");
    item.value = String(option.analysis.id);
    item.textContent = portfolioPlanLabel(option, orders, latestId);
    item.selected = option.analysis.id === selectedPortfolioAnalysisId;
    elements.portfolioPlanSelect.append(item);
  }
  elements.portfolioPlanSelect.disabled = options.length < 2;
  return options.find(
    (option) => option.analysis?.id === selectedPortfolioAnalysisId
  ) || null;
}

function renderApproval(analysis, risk, approval, orderPlan, executionApproval, snapshot, operation, orders = []) {
  const workflowRunning = ["shadow-run", "automated-run"].includes(operation?.command)
    && operation.status === "running";
  const cancellable = operation?.command === "shadow-run" && operation.status === "running";
  elements.buildOrderPlan.disabled = workflowRunning && !cancellable;
  elements.buildOrderPlan.dataset.analysisId = "";
  elements.buildOrderPlan.dataset.action = cancellable ? "cancel" : "refresh";
  elements.approvePortfolioChange.disabled = true;
  elements.approvePortfolioChange.dataset.analysisId = "";
  elements.approvePortfolioChange.textContent = "승인";
  const proposal = analysis?.result?.proposal;
  const currentApproval = approval?.analysis_id === analysis?.id ? approval : null;
  const currentOrderPlan = currentApproval && orderPlan?.approval_id === currentApproval.id
    ? orderPlan
    : null;
  elements.buildOrderPlan.textContent = cancellable ? "생성 취소" : "계획 생성";
  if (!analysis || proposal?.status !== "proposed") {
    elements.approvalStatus.textContent = !analysis
      ? "승인할 목표 포트폴리오 제안이 없습니다."
      : analysis.result.decision === "hold"
        ? "HOLD 결정 완료 · 실행할 주문 없음"
        : "변경 검토 완료 · 실행할 목표 수량 제안 없음";
    return;
  }
  if (
    executionApproval
    && currentOrderPlan
    && executionApproval.order_plan_id === currentOrderPlan.id
  ) {
    const planOrders = orders.filter((order) => order.order_plan_id === currentOrderPlan.id);
    const failedOrders = orders.filter((order) => order.order_plan_id === currentOrderPlan.id
      && ["UNKNOWN", "REJECTED"].includes(order.state));
    const waitingOrders = planOrders.filter((order) => order.state === "RISK_APPROVED");
    const priceWaitingOrders = waitingOrders.filter((order) =>
      order.price_check_status === "BLOCKED"
    );
    const submittedOrders = planOrders.filter((order) =>
      ["SUBMITTING", "SUBMITTED", "PARTIALLY_FILLED"].includes(order.state)
    );
    const canceledOrders = planOrders.filter((order) =>
      ["CANCELED", "EXPIRED"].includes(order.state)
    );
    const filledOrders = planOrders.filter((order) => order.state === "FILLED");
    elements.approvePortfolioChange.textContent = "승인 완료";
    if (failedOrders.length) {
      elements.approvalStatus.textContent = `주문 확인 필요 ${failedOrders.length}건 · 주문 상태에서 원인을 확인해 주세요.`;
    } else if (priceWaitingOrders.length) {
      elements.approvalStatus.textContent = `승인 완료 · ${priceWaitingOrders.length}건이 AI 허용 가격 범위 안으로 돌아오기를 기다리고 있습니다.`;
    } else if (waitingOrders.length) {
      elements.approvalStatus.textContent = `승인 완료 · 내부 주문 ${waitingOrders.length}건이 시장별 정규장 전송을 기다리고 있습니다.`;
    } else if (submittedOrders.length) {
      elements.approvalStatus.textContent = `승인 완료 · KIS 주문 ${submittedOrders.length}건의 체결을 확인하고 있습니다.`;
    } else if (canceledOrders.length) {
      elements.approvalStatus.textContent = `승인된 내부 주문 ${canceledOrders.length}건은 KIS 전송 전 취소됐습니다.`;
    } else if (filledOrders.length) {
      elements.approvalStatus.textContent = `승인한 주문 ${filledOrders.length}건이 모두 체결됐습니다.`;
    } else {
      elements.approvalStatus.textContent = "승인한 주문 처리가 완료됐습니다.";
    }
    return;
  }
  if (currentOrderPlan?.status === "AWAITING_FX") {
    const funding = foreignExchangeRequirement(currentOrderPlan.plan);
    elements.approvalStatus.textContent = `환전 대기 계획이 보관되어 있습니다. ${funding}. KIS 환전과 계좌 동기화 후 같은 계획을 다시 승인할 수 있습니다.`;
    elements.approvePortfolioChange.textContent = "환전 후 승인";
    elements.approvePortfolioChange.dataset.analysisId = String(analysis.id);
    elements.approvePortfolioChange.disabled = false;
    return;
  }
  if (isPlanContextStale(analysis, snapshot)) {
    elements.approvalStatus.textContent = "이 계획의 계좌 기준 시간이 만료되어 다시 승인할 수 없습니다. 새 계획을 생성해 주세요.";
    return;
  }
  if (currentOrderPlan?.status === "BLOCKED") {
    elements.approvalStatus.textContent = "주문 계획이 리스크 검사에서 차단되어 실행 승인되지 않았습니다.";
    return;
  }
  if (currentOrderPlan) {
    elements.approvalStatus.textContent = "이전 통합 승인이 중간 단계에서 멈췄습니다. 안전 검사를 다시 확인하고 완료할 수 있습니다.";
    elements.approvePortfolioChange.textContent = "승인";
    elements.approvePortfolioChange.dataset.analysisId = String(analysis.id);
    elements.approvePortfolioChange.disabled = false;
    return;
  }
  elements.approvePortfolioChange.textContent = "승인";
  const plan = risk?.plan;
  const matches = risk?.passed
    && plan?.evaluation_scope === "proposal"
    && plan?.analysis_id === analysis.id
    && plan?.snapshot_id === analysis.snapshot_id;
  if (!matches) {
    elements.approvalStatus.textContent = "이 제안과 일치하는 리스크 검사 통과가 필요합니다.";
    return;
  }
  elements.approvalStatus.textContent = "한 번의 승인으로 제안을 고정하고 리스크 검사 후 내부 주문을 생성합니다. KIS에는 전송하지 않습니다.";
  elements.approvePortfolioChange.dataset.analysisId = String(analysis.id);
  elements.approvePortfolioChange.disabled = false;
}

function submissionSessionLabel(order) {
  if (order.submission_session) {
    const session = order.submission_session;
    return `${session.label} · ${session.regular_hours} ${session.timezone}`;
  }
  const market = String(order.market || "");
  if (market === "KRX") return "국내 정규장 · 09:00~15:30 Asia/Seoul";
  if (["NASD", "NYSE", "AMEX"].includes(market)) {
    return "미국 정규장 · 09:30~16:00 America/New_York";
  }
  return `${market || "시장"} 정규장 확인 후 제출`;
}

function renderOrderPlan(orderPlan, executionApproval, snapshot, orders = []) {
  elements.orderPlanBlockers.replaceChildren();
  elements.orderPlanOrders.replaceChildren();
  const planOrders = orderPlan
    ? orders.filter((order) => order.order_plan_id === orderPlan.id)
    : [];
  const needsAttention = planOrders.some((order) =>
    ["RISK_APPROVED", "SUBMITTING", "UNKNOWN", "REJECTED"].includes(order.state)
  );
  if (orderPlan && executionApproval?.order_plan_id === orderPlan.id && !needsAttention) {
    orderPlan = null;
  }
  if (!orderPlan) {
    elements.orderPlanMeta.textContent = "";
    elements.orderPlanStatus.textContent = "초안 없음";
    elements.orderPlanStatus.className = "decision";
    elements.executionApprovalStatus.textContent = "실행 승인할 주문 초안이 없습니다.";
    return;
  }

  const plan = orderPlan.plan || {};
  const blocked = orderPlan.status === "BLOCKED";
  const awaitingFx = orderPlan.status === "AWAITING_FX";
  const quantityPlanBlocked = (plan.blockers || []).some((message) =>
    String(message).includes("이전 비중 형식")
      || String(message).includes("목표 수량을 명시")
  );
  const snapshotCapturedAt = Date.parse(snapshot?.captured_at);
  const stale = !executionApproval
    && (!snapshot
      || orderPlan.snapshot_id !== snapshot.id
      || !Number.isFinite(snapshotCapturedAt)
      || Date.now() - snapshotCapturedAt > 30 * 60 * 1000);
  elements.orderPlanMeta.textContent = orderPlan.preview
    ? "승인 전 미리보기 · 저장되지 않음"
    : `승인 #${orderPlan.approval_id} · ${new Date(orderPlan.created_at).toLocaleString("ko-KR")}`;
  elements.orderPlanStatus.textContent = quantityPlanBlocked ? "새 수량 계획 필요" : awaitingFx ? "환전 대기" : stale ? "갱신 필요" : blocked ? "주문 보류" : "주문 준비안";
  elements.orderPlanStatus.className = `decision ${blocked || stale || awaitingFx ? "blocked" : "review"}`;

  for (const message of plan.blockers || []) {
    const item = document.createElement("li");
    item.textContent = message;
    elements.orderPlanBlockers.append(item);
  }
  for (const order of plan.orders || []) {
    const item = document.createElement("li");
    const side = document.createElement("span");
    side.textContent = order.side === "BUY" ? "매수" : "매도";
    side.className = order.side === "BUY" ? "buy" : "sell";
    const name = document.createElement("strong");
    name.textContent = `${order.name} (${order.symbol})`;
    const quantityValue = document.createElement("span");
    quantityValue.textContent = quantity(order.quantity);
    const price = document.createElement("span");
    const basePrice = order.currency === order.base_currency
      ? ""
      : ` · 환산 ${money(order.base_price, order.base_currency)}`;
    price.textContent = `${money(order.limit_price, order.currency)} 지정가${basePrice}`;
    const priceRange = document.createElement("span");
    priceRange.textContent = order.minimum_price && order.maximum_price
      ? `AI 허용 ${money(order.minimum_price, order.currency)}~${money(order.maximum_price, order.currency)}`
      : "AI 허용 가격 범위 없음";
    const transition = document.createElement("span");
    transition.textContent = `${quantity(order.current_quantity)} → ${quantity(order.target_quantity)}`;
    const session = document.createElement("span");
    session.className = "submission-session";
    session.textContent = submissionSessionLabel(order);
    item.append(side, name, quantityValue, price, priceRange, transition, session);
    elements.orderPlanOrders.append(item);
  }

  if (executionApproval?.order_plan_id === orderPlan.id) {
    elements.executionApprovalStatus.textContent = `실행 승인 완료 · ${new Date(executionApproval.approved_at).toLocaleString("ko-KR")} · KIS 주문 미전송`;
    return;
  }
  if (awaitingFx) {
    const funding = foreignExchangeRequirement(plan);
    elements.executionApprovalStatus.textContent = `이 계획은 보관됩니다. ${funding}. KIS에서 환전 후 계좌 동기화하고 같은 계획을 승인해 주세요.`;
    return;
  }
  if (stale) {
    elements.executionApprovalStatus.textContent = "이 계획은 이전 계좌 정보를 기준으로 만들어졌어요. 새 주문 계획을 준비해 주세요.";
    return;
  }
  if (blocked) {
    elements.executionApprovalStatus.textContent = quantityPlanBlocked
      ? "이전 비중 제안 또는 목표 수량이 빠진 제안은 주문으로 만들지 않습니다. 새 계획을 생성해 주세요."
      : orderPlan.preview
      ? "미리보기에서 차단 사유가 확인됐습니다. 승인되지 않았습니다."
      : "통합 승인 중 주문 계획이 차단됐습니다.";
    return;
  }
  if (orderPlan.preview) {
    elements.executionApprovalStatus.textContent = "미리보기 완료 · 아직 승인되거나 저장되지 않았습니다.";
    return;
  }
  elements.executionApprovalStatus.textContent = "통합 승인을 완료하면 내부 주문이 생성됩니다. KIS 주문은 별도 제출입니다.";
}

function renderAnalysisHistory(history) {
  elements.analysisHistory.replaceChildren();
  elements.analysisHistoryCount.textContent = `${history.length}건`;
  if (history.length === 0) {
    const empty = document.createElement("li");
    empty.className = "analysis-history-empty";
    empty.textContent = "저장된 AI 판단이 없습니다.";
    elements.analysisHistory.append(empty);
    return;
  }
  for (const analysis of history) {
    const item = document.createElement("li");
    const result = analysis.result;
    const decision = document.createElement("span");
    decision.className = `decision ${result.decision}`;
    decision.textContent = result.decision === "hold" ? "HOLD" : "REVIEW";
    const confidence = Number(result.confidence);
    const values = [
      new Date(analysis.created_at).toLocaleString("ko-KR"),
      decision,
      Number.isFinite(confidence) ? `${number.format(confidence * 100)}%` : "-",
      result.summary || "-",
    ];
    for (const value of values) {
      if (value instanceof HTMLElement) {
        item.append(value);
      } else {
        const span = document.createElement("span");
        span.textContent = value;
        item.append(span);
      }
    }
    elements.analysisHistory.append(item);
  }
}

function renderOrderHistory(orders) {
  elements.orderHistory.replaceChildren();
  elements.orderCount.textContent = `${orders.length}건`;
  if (orders.length === 0) {
    const empty = document.createElement("li");
    empty.className = "order-empty";
    empty.textContent = "생성된 내부 주문 레코드가 없습니다.";
    elements.orderHistory.append(empty);
    return;
  }
  const stateLabels = {
    RISK_APPROVED: "실행 승인",
    SUBMITTING: "제출 중",
    SUBMITTED: "접수",
    PARTIALLY_FILLED: "부분 체결",
    CANCEL_REQUESTED: "취소 확인 중",
    FILLED: "체결 완료",
    CANCELED: "취소",
    REJECTED: "거부",
    UNKNOWN: "확인 필요",
  };
  for (const order of orders) {
    const item = document.createElement("li");
    const fill = Number(order.filled_quantity || 0);
    const fillPrice = fill > 0 && order.average_fill_price
      ? ` · 평균 ${money(order.average_fill_price, order.currency)}`
      : "";
    const priceCheck = order.price_check_status === "BLOCKED"
      ? `가격 대기 · ${order.price_check_reason || "AI 허용 범위 밖"}`
      : order.price_check_status === "ALLOWED" && order.last_checked_price
        ? `가격 확인 ${money(order.last_checked_price, order.currency)}`
        : order.minimum_price && order.maximum_price
          ? `AI 허용 ${money(order.minimum_price, order.currency)}~${money(order.maximum_price, order.currency)}`
          : "AI 허용 가격 범위 없음";
    const values = [
      new Date(order.created_at).toLocaleString("ko-KR"),
      stateLabels[order.state] || order.state,
      order.symbol,
      order.side === "BUY" ? "매수" : "매도",
      `${quantity(fill)} / ${quantity(order.quantity)}주`,
      `${money(order.limit_price, order.currency)} 지정가${fillPrice}`,
      priceCheck,
      submissionSessionLabel(order),
    ];
    for (const value of values) {
      const span = document.createElement("span");
      span.textContent = value;
      item.append(span);
    }
    elements.orderHistory.append(item);
  }
}

function renderOrderControl(control, selectedPlan, orders = []) {
  const enabled = Boolean(control?.orders_enabled);
  const unresolved = Number(control?.unresolved_order_count || 0);
  const open = Number(control?.open_order_count || 0);
  const nonReplaceable = Number(
    control?.non_replaceable_open_order_count ?? unresolved
  );
  const selectedOrderPlanId = selectedPlan?.order_plan?.id;
  const replaceableFromAnotherPlan = orders.some((order) =>
    order.state === "RISK_APPROVED" && order.order_plan_id !== selectedOrderPlanId
  );
  elements.ordersEnabled.checked = enabled;
  elements.orderControlLabel.textContent = unresolved > 0
    ? `확인 필요 ${unresolved}건`
    : open > 0 ? `진행 중 ${open}건`
    : enabled ? "신규 주문 허용" : "신규 주문 중지";
  elements.ordersEnabled.closest("label").classList.toggle(
    "paused",
    !enabled || open > 0,
  );
  if (!enabled || nonReplaceable > 0) {
    elements.approvePortfolioChange.disabled = true;
  } else if (
    replaceableFromAnotherPlan
    && elements.approvePortfolioChange.dataset.analysisId
    && !elements.approvePortfolioChange.disabled
  ) {
    elements.approvePortfolioChange.textContent = "대기 계획 교체 승인";
    elements.approvalStatus.textContent += " 승인하면 기존 계획의 KIS 미전송 대기 주문은 취소되고 이 계획으로 교체됩니다.";
  }
}

function renderRiskEvaluation(evaluation) {
  elements.riskViolations.replaceChildren();
  if (!evaluation) return;
  const scope = evaluation.plan?.evaluation_scope === "proposal"
    ? "제안 사전검사"
    : "주문 계획 검사";
  elements.riskMeta.textContent = `${scope} · ${new Date(evaluation.created_at).toLocaleString("ko-KR")} · ${evaluation.policy_hash.slice(0, 8)}`;
  elements.riskStatus.textContent = evaluation.passed ? "PASS" : "BLOCKED";
  elements.riskStatus.className = `decision ${evaluation.passed ? "hold" : "blocked"}`;
  const violations = evaluation.violations || [];
  if (violations.length === 0) {
    const item = document.createElement("li");
    item.textContent = "모든 리스크 규칙을 통과했습니다.";
    elements.riskViolations.append(item);
    return;
  }
  for (const violation of violations) {
    const item = document.createElement("li");
    item.textContent = `${violation.code}: ${violation.message}`;
    elements.riskViolations.append(item);
  }
}

function renderResearchContext(storedContext) {
  elements.researchItems.replaceChildren();
  if (!storedContext) {
    const empty = document.createElement("li");
    empty.className = "research-empty";
    empty.textContent = "저장된 연구 컨텍스트가 없습니다.";
    elements.researchItems.append(empty);
    return;
  }
  const context = storedContext.content;
  elements.researchMeta.textContent = `${new Date(context.captured_at).toLocaleString("ko-KR")} · ${context.items.length}건`;
  for (const research of context.items) {
    const item = document.createElement("li");
    const category = document.createElement("span");
    category.className = "research-category";
    category.textContent = research.category.toUpperCase();
    const title = document.createElement("strong");
    title.textContent = research.title;
    const source = document.createElement("a");
    source.href = research.source.url;
    source.target = "_blank";
    source.rel = "noopener noreferrer";
    source.textContent = research.source.name;
    const published = document.createElement("time");
    published.dateTime = research.source.published_at;
    published.textContent = new Date(research.source.published_at).toLocaleString("ko-KR");
    item.append(category, title, source, published);
    elements.researchItems.append(item);
  }
}

function renderAuditHistory(events) {
  elements.auditHistory.replaceChildren();
  elements.auditCount.textContent = `${events.length}건`;
  if (events.length === 0) {
    const empty = document.createElement("li");
    empty.className = "audit-empty";
    empty.textContent = "저장된 운용 기록이 없습니다.";
    elements.auditHistory.append(empty);
    return;
  }

  const labels = {
    "account_snapshot.saved": "계좌 스냅샷",
    "ai_analysis.saved": "AI 분석",
    "risk_evaluation.completed": "리스크 검사",
    "proposal.approved": "포트폴리오 제안 승인",
    "order_plan.created": "주문 초안 생성",
    "order_execution.approved": "주문 실행 승인",
    "order.created": "내부 주문 생성",
    "order.price_checked": "AI 허용 가격 확인",
    "order.state_changed": "주문 상태 변경",
    "order.reconciled": "체결 대조",
    "order_submission.enabled": "신규 주문 허용",
    "order_submission.disabled": "신규 주문 중지",
    "research_context.saved": "연구 데이터",
  };
  for (const event of events) {
    const item = document.createElement("li");
    const payload = event.payload || {};
    let detail;
    if (event.event_type === "ai_analysis.saved") {
      detail = `${String(payload.decision || "-").toUpperCase()} · 신뢰도 ${number.format(Number(payload.confidence || 0) * 100)}%`;
    } else if (event.event_type === "risk_evaluation.completed") {
      detail = payload.passed ? "PASS" : `BLOCKED · ${(payload.violation_codes || []).length}건`;
    } else if (event.event_type === "proposal.approved") {
      detail = `분석 #${payload.analysis_id} · 리스크 검사 #${payload.risk_evaluation_id}`;
    } else if (event.event_type === "order_plan.created") {
      const status = payload.status === "DRAFT"
        ? "주문 준비안"
        : payload.status === "BLOCKED" ? "주문 보류" : payload.status;
      detail = `승인 #${payload.approval_id} · ${status} · ${payload.order_count}건`;
    } else if (event.event_type === "order_execution.approved") {
      detail = `주문 초안 #${payload.order_plan_id} · 리스크 검사 #${payload.risk_evaluation_id}`;
    } else if (event.event_type === "order.created") {
      detail = `${payload.symbol} · ${payload.side} · ${payload.state}`;
    } else if (event.event_type === "order.price_checked") {
      detail = payload.status === "ALLOWED"
        ? `허용 · ${payload.current_price || "-"}`
        : `대기 · ${payload.reason || "허용 범위 밖"}`;
    } else if (event.event_type === "order.state_changed") {
      detail = `${payload.from} → ${payload.to}`;
    } else if (event.event_type === "order.reconciled") {
      detail = `${payload.from} → ${payload.to} · ${quantity(payload.filled_quantity)}`;
    } else if (event.event_type.startsWith("order_submission.")) {
      detail = payload.orders_enabled ? "주문 제출 경로 활성화" : "주문 제출 경로 차단";
    } else if (event.event_type === "research_context.saved") {
      detail = `${payload.item_count || 0}건 · ${(payload.categories || []).join(", ")}`;
    } else {
      detail = `${payload.position_count || 0}종목 · ${payload.environment === "paper" ? "모의" : "실전"}`;
    }
    const values = [
      new Date(event.created_at).toLocaleString("ko-KR"),
      labels[event.event_type] || event.event_type,
      `#${event.entity_id}`,
      detail,
    ];
    for (const value of values) {
      const span = document.createElement("span");
      span.textContent = value;
      item.append(span);
    }
    elements.auditHistory.append(item);
  }
}

async function loadDashboard() {
  try {
    const [
      latestResponse,
      historyResponse,
      analysisResponse,
      analysisHistoryResponse,
      portfolioPlansResponse,
      auditResponse,
      healthResponse,
      riskResponse,
      researchResponse,
      latestOperationResponse,
      operationHistoryResponse,
      scheduleResponse,
      ordersResponse,
      orderControlResponse,
      riskPolicyResponse,
    ] = await Promise.all([
      fetch("/api/snapshots/latest", { cache: "no-store" }),
      fetch("/api/snapshots?limit=20", { cache: "no-store" }),
      fetch("/api/analyses/latest", { cache: "no-store" }),
      fetch("/api/analyses?limit=20", { cache: "no-store" }),
      fetch("/api/portfolio-plans?limit=20", { cache: "no-store" }),
      fetch("/api/audit?limit=50", { cache: "no-store" }),
      fetch("/api/health", { cache: "no-store" }),
      fetch("/api/risk/latest", { cache: "no-store" }),
      fetch("/api/research/latest", { cache: "no-store" }),
      fetch("/api/operations/latest", { cache: "no-store" }),
      fetch("/api/operations?limit=20", { cache: "no-store" }),
      fetch("/api/schedule", { cache: "no-store" }),
      fetch("/api/orders?limit=50", { cache: "no-store" }),
      fetch("/api/order-control", { cache: "no-store" }),
      fetch("/api/risk-policy", { cache: "no-store" }),
    ]);
    if (
      !latestResponse.ok
      || !historyResponse.ok
      || !analysisResponse.ok
      || !analysisHistoryResponse.ok
      || !portfolioPlansResponse.ok
      || !auditResponse.ok
      || !healthResponse.ok
      || !riskResponse.ok
      || !researchResponse.ok
      || !latestOperationResponse.ok
      || !operationHistoryResponse.ok
      || !scheduleResponse.ok
      || !ordersResponse.ok
      || !orderControlResponse.ok
      || !riskPolicyResponse.ok
    ) {
      throw new Error("API request failed");
    }
    const latest = await latestResponse.json();
    const history = await historyResponse.json();
    const analysis = await analysisResponse.json();
    const portfolioPlans = await portfolioPlansResponse.json();
    const risk = await riskResponse.json();
    const orders = await ordersResponse.json();
    const orderControl = await orderControlResponse.json();
    const latestOperation = await latestOperationResponse.json();
    const riskPolicy = await riskPolicyResponse.json();
    if (elements.riskPolicyStatus.dataset.state !== "saving") {
      renderRiskPolicy(riskPolicy);
    }
    if (!elements.riskPolicyStatus.dataset.state) {
      setRiskPolicyStatus("이전 설정 사용 중", "");
    }
    renderSnapshot(latest);
    renderHistory(history);
    renderCharts(latest, history);
    const selectedPlan = selectPortfolioPlan(portfolioPlans, analysis, orders);
    const selectedAnalysis = selectedPlan?.analysis || null;
    const selectedRisk = selectedPlan?.risk || (
      selectedAnalysis?.id === analysis?.id ? risk : null
    );
    const selectedApproval = selectedPlan?.proposal_approval || null;
    const selectedOrderPlan = selectedPlan?.order_plan || null;
    const selectedExecutionApproval = selectedPlan?.execution_approval || null;
    renderAnalysis(selectedAnalysis);
    renderAnalysisHistory(await analysisHistoryResponse.json());
    renderAuditHistory(await auditResponse.json());
    renderHealth(await healthResponse.json());
    renderRiskEvaluation(selectedRisk);
    renderResearchContext(await researchResponse.json());
    renderOperations(
      latestOperation,
      await operationHistoryResponse.json(),
      risk,
      analysis,
    );
    renderSchedule(await scheduleResponse.json());
    renderApproval(
      selectedAnalysis,
      selectedRisk,
      selectedApproval,
      selectedOrderPlan,
      selectedExecutionApproval,
      latest,
      latestOperation,
      orders,
    );
    if (!selectedPlan && analysis) {
      elements.analysisDecision.textContent = "새 계획 필요";
      elements.analysisDecision.className = "decision review";
      elements.analysisSummary.textContent = "기존 계획은 계좌 기준 시간이 만료됐거나 이미 종료되어 승인할 수 없습니다. 새 계획을 생성해 주세요.";
      elements.approvalStatus.textContent = "승인 가능한 계획이 없습니다. 새 계획을 생성해 주세요.";
    }
    renderOrderPlan(selectedOrderPlan, selectedExecutionApproval, latest, orders);
    renderOrderHistory(orders);
    renderOrderControl(orderControl, selectedPlan, orders);
    if (planWorkflowRequested && ["failed", "canceled"].includes(latestOperation?.status)) {
      planWorkflowRequested = false;
      planWorkflowRetryCount = 0;
    } else if (
      planWorkflowRequested
      && latestOperation?.status === "completed"
      && latestOperation.analysis_id === analysis?.id
    ) {
      const matchingRisk = risk?.plan?.evaluation_scope === "proposal"
        && risk.plan.analysis_id === analysis.id;
      if (analysis.result?.proposal?.status === "proposed" && matchingRisk && !risk.passed) {
        const reason = (risk.violations || [])
          .map((item) => item.message)
          .filter(Boolean)
          .join(" · ");
        showAccountAction(
          `주문 계획 중단 · ${reason || "리스크 기준을 통과하지 못했어요."}`,
          "error",
          "plan",
        );
        elements.approvalStatus.textContent = "리스크 검사에서 주문 계획이 중단됐습니다. 위 진행 상태에서 사유를 확인해 주세요.";
      } else if (analysis.result?.proposal?.status === "proposed") {
        const response = await fetch("/api/order-plans/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ analysis_id: analysis.id }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "주문 계획을 계산하지 못했어요.");
        renderOrderPlan(result, null, latest);
        const previewBlockers = result.plan?.blockers || [];
        if (result.status === "BLOCKED") {
          elements.approvePortfolioChange.disabled = true;
          showAccountAction(
            "계획 생성 완료 · 승인 전 확인 필요",
            "error",
            "plan",
          );
          elements.approvalStatus.textContent = `승인 전 해결이 필요합니다. ${previewBlockers.join(" · ")}`;
        } else if (result.status === "AWAITING_FX") {
          const funding = foreignExchangeRequirement(result.plan);
          showAccountAction("계획 생성 완료 · 환전 필요", "success", "plan");
          elements.approvalStatus.textContent = `${funding}. 해당 외화를 환전하고 계좌 동기화한 뒤, 이 목표 수량 계획을 그대로 승인할 수 있습니다.`;
        } else {
          showAccountAction(
            `계획 생성 완료 · ${actionTime()}`,
            "success",
            "plan",
          );
          elements.approvalStatus.textContent = "계획 미리보기가 준비됐습니다. 내용을 확인한 뒤 승인할 수 있습니다.";
        }
      } else {
        showAccountAction(
          "분석 완료 · 지금은 필요한 주문이 없어요",
          "success",
          "plan",
        );
        elements.approvalStatus.textContent = "분석 결과 지금은 필요한 주문이 없습니다.";
      }
      planWorkflowRequested = false;
      planWorkflowRetryCount = 0;
    }
    return true;
  } catch (error) {
    elements.statusDot.className = "status-dot error";
    elements.statusLabel.textContent = "연결 오류";
    elements.capturedAt.textContent = friendlyOperationError(error.message);
    if (planWorkflowRequested) {
      if (planWorkflowRetryCount < 5) {
        planWorkflowRetryCount += 1;
        showAccountAction(
          "진행 상태 연결이 잠시 끊겼어요. 다시 확인하고 있어요.",
          "working",
          "plan",
        );
        window.setTimeout(loadDashboard, 1500);
      } else {
        showAccountAction(
          "진행 상태를 불러오지 못했어요. 계획 생성을 다시 눌러 주세요.",
          "error",
          "plan",
        );
        planWorkflowRequested = false;
        planWorkflowRetryCount = 0;
        elements.buildOrderPlan.textContent = "계획 생성";
        elements.buildOrderPlan.disabled = false;
      }
    }
    return false;
  }
}
let resizeFrame = null;
window.addEventListener("resize", () => {
  if (resizeFrame) window.cancelAnimationFrame(resizeFrame);
  resizeFrame = window.requestAnimationFrame(() => renderCharts(chartSnapshot, chartHistory));
});
elements.syncAccount.addEventListener("click", async () => {
  elements.syncAccount.disabled = true;
  elements.syncAccount.classList.add("is-loading");
  elements.syncAccount.setAttribute("aria-busy", "true");
  showSyncFeedback("동기화 중", "working");
  elements.statusDot.className = "status-dot warning";
  elements.statusLabel.textContent = "KIS 계좌 동기화 중";
  elements.capturedAt.textContent = "국내·해외 잔고를 읽고 있습니다.";
  try {
    const response = await fetch("/api/account/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계좌 동기화에 실패했습니다.");
    if (!await loadDashboard()) throw new Error("동기화한 계좌 정보를 화면에 표시하지 못했습니다.");
    showSyncFeedback(`완료 · ${actionTime()}`, "success");
  } catch (error) {
    elements.statusDot.className = "status-dot error";
    elements.statusLabel.textContent = "동기화 지연";
    elements.capturedAt.textContent = "마지막으로 확인된 계좌 정보를 표시하고 있습니다.";
    showSyncFeedback("잠시 후 다시 시도", "error");
  } finally {
    elements.syncAccount.disabled = false;
    elements.syncAccount.classList.remove("is-loading");
    elements.syncAccount.removeAttribute("aria-busy");
  }
});
elements.reconcileOrders.addEventListener("click", async () => {
  elements.reconcileOrders.disabled = true;
  elements.orderSyncStatus.textContent = "KIS 확인 중";
  try {
    const response = await fetch("/api/orders/reconcile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "체결 동기화에 실패했습니다.");
    await loadDashboard();
    elements.orderSyncStatus.textContent = result.active_order_count > 0
      ? `${result.matched_order_count}/${result.active_order_count}건 대조`
      : "대조할 주문 없음";
  } catch (error) {
    elements.orderSyncStatus.textContent = friendlyOperationError(error.message);
  } finally {
    elements.reconcileOrders.disabled = false;
  }
});
elements.ordersEnabled.addEventListener("change", async () => {
  elements.ordersEnabled.disabled = true;
  try {
    const response = await fetch("/api/order-control", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ orders_enabled: elements.ordersEnabled.checked }),
    });
    if (!response.ok) throw new Error("주문 제어 상태 변경에 실패했습니다.");
    await loadDashboard();
  } catch {
    elements.ordersEnabled.checked = !elements.ordersEnabled.checked;
  } finally {
    elements.ordersEnabled.disabled = false;
  }
});
async function saveAutomationSchedule() {
  const rawValue = elements.automationIntervalValue.value.trim();
  const intervalValue = rawValue ? Number(rawValue) : null;
  elements.automationStatus.textContent = "저장 중";
  try {
    const response = await fetch("/api/schedule", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        enabled: elements.automationEnabled.checked,
        interval_value: intervalValue,
        interval_unit: elements.automationIntervalUnit.value,
      }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "자동 운용 설정을 저장하지 못했습니다.");
    renderSchedule(result);
  } catch (error) {
    elements.automationStatus.textContent = friendlyOperationError(error.message);
    await loadDashboard();
  }
}
elements.automationEnabled.addEventListener("change", saveAutomationSchedule);
elements.automationIntervalValue.addEventListener("change", saveAutomationSchedule);
elements.automationIntervalUnit.addEventListener("change", saveAutomationSchedule);
elements.riskAppetite.addEventListener("change", async () => {
  riskPolicyAppetite = elements.riskAppetite.value;
  window.clearTimeout(riskPolicySaveTimer);
  await saveRiskPolicy({});
});
async function cancelPlanGeneration() {
  elements.buildOrderPlan.disabled = true;
  elements.buildOrderPlan.textContent = "생성 취소";
  showAccountAction("계획 생성 취소 요청 중", "working", "analysis");
  try {
    const response = await fetch("/api/operations/shadow-run/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계획 생성을 취소하지 못했어요.");
    elements.approvalStatus.textContent = "진행 중인 AI 결과를 폐기하고 작업을 정리하고 있어요.";
    window.setTimeout(loadDashboard, 200);
  } catch (error) {
    showAccountAction(friendlyOperationError(error.message), "error", "analysis");
    elements.buildOrderPlan.disabled = false;
    elements.buildOrderPlan.textContent = "생성 취소";
    window.setTimeout(loadDashboard, 200);
  }
}
elements.buildOrderPlan.addEventListener("click", async () => {
  if (elements.buildOrderPlan.dataset.action === "cancel") {
    await cancelPlanGeneration();
    return;
  }
  elements.buildOrderPlan.disabled = true;
  elements.buildOrderPlan.dataset.action = "cancel";
  elements.buildOrderPlan.textContent = "생성 취소";
  showAccountAction("계획 생성 · 설정 저장 중", "working", "ollama");
  try {
    window.clearTimeout(riskPolicySaveTimer);
    const policySaved = await saveRiskPolicy(riskPolicyValues);
    if (!policySaved) throw new Error("계획 변수를 저장하지 못했습니다.");
    showAccountAction("계획 생성 · Ollama 확인 중", "working", "ollama");
    const response = await fetch("/api/operations/shadow-run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_request: elements.aiPlanRequest.value.trim() }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계획 생성을 시작하지 못했어요.");
    planWorkflowRequested = true;
    planWorkflowRetryCount = 0;
    elements.buildOrderPlan.disabled = false;
    elements.buildOrderPlan.dataset.action = "cancel";
    elements.buildOrderPlan.textContent = "생성 취소";
    elements.approvalStatus.textContent = "Ollama와 최신 계좌를 확인해 계획을 생성하고 있어요.";
    window.setTimeout(loadDashboard, 300);
  } catch (error) {
    const message = friendlyOperationError(error.message);
    elements.executionApprovalStatus.textContent = message;
    showAccountAction(message, "error", "ollama");
    planWorkflowRequested = false;
    planWorkflowRetryCount = 0;
    elements.buildOrderPlan.dataset.action = "refresh";
    elements.buildOrderPlan.textContent = "계획 생성";
    elements.buildOrderPlan.disabled = false;
  }
});
elements.approvePortfolioChange.addEventListener("click", async () => {
  const analysisId = Number(elements.approvePortfolioChange.dataset.analysisId);
  if (!analysisId) {
    elements.approvalStatus.textContent = "승인할 최신 계획 정보를 다시 확인하고 있습니다.";
    await loadDashboard();
    return;
  }
  elements.approvePortfolioChange.disabled = true;
  elements.approvePortfolioChange.textContent = "승인 중";
  elements.approvalStatus.textContent = "포트폴리오 변경과 내부 주문 실행 승인을 저장하고 있습니다.";
  try {
    const response = await fetch("/api/portfolio-changes/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ analysis_id: analysisId }),
    });
    const result = await response.json();
    if (!response.ok) {
      throw new Error(result.error || "승인에 실패했습니다.");
    }
    const orderCount = result.order_plan?.plan?.orders?.length || 0;
    const awaitingFx = result.order_plan?.status === "AWAITING_FX";
    const funding = foreignExchangeRequirement(result.order_plan?.plan);
    const message = awaitingFx
      ? `계획 보관 완료 · ${funding}. 환전하고 계좌 동기화한 뒤 같은 계획을 다시 승인해 주세요.`
      : orderCount
      ? `${Number(result.superseded_order_count || 0) > 0 ? `기존 미전송 주문 ${result.superseded_order_count}건 취소 · ` : ""}승인 완료 · 내부 주문 ${orderCount}건 생성 · 시장별 정규장 전송 대기`
      : "승인 완료 · 실행할 주문 없음";
    elements.approvePortfolioChange.textContent = "승인 완료";
    elements.approvalStatus.textContent = message;
    showAccountAction(message, "success", "plan");
    await loadDashboard();
  } catch (error) {
    elements.approvalStatus.textContent = friendlyOperationError(error.message);
    elements.approvePortfolioChange.textContent = "승인";
    elements.approvePortfolioChange.disabled = false;
  }
});
elements.portfolioPlanSelect.addEventListener("change", async () => {
  selectedPortfolioAnalysisId = Number(elements.portfolioPlanSelect.value);
  await loadDashboard();
});
loadDashboard();
