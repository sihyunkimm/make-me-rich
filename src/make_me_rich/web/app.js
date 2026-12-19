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
  returnChart: document.querySelector("#return-chart"),
  returnSummary: document.querySelector("#return-summary"),
  changeChart: document.querySelector("#change-chart"),
  changeSummary: document.querySelector("#change-summary"),
  chartTooltip: document.querySelector("#chart-tooltip"),
  profitLoss: document.querySelector("#profit-loss"),
  overseasProfitLoss: document.querySelector("#overseas-profit-loss"),
  costBasisNote: document.querySelector("#cost-basis-note"),
  allocationBasis: document.querySelector("#allocation-basis"),
  positions: document.querySelector("#positions"),
  emptyState: document.querySelector("#empty-state"),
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
  requestUnderstanding: document.querySelector("#request-understanding"),
  proposalAllocations: document.querySelector("#proposal-allocations"),
  proposalTotal: document.querySelector("#proposal-total"),
  aiPlanRequest: document.querySelector("#ai-plan-request"),
  portfolioPlanSelect: document.querySelector("#portfolio-plan-select"),
  approvalStatus: document.querySelector("#approval-status"),
  buildOrderPlan: document.querySelector("#build-order-plan"),
  approvePortfolioChange: document.querySelector("#approve-portfolio-change"),
  orderPlanMeta: document.querySelector("#order-plan-meta"),
  orderPlanStatus: document.querySelector("#order-plan-status"),
  orderPlanBlockers: document.querySelector("#order-plan-blockers"),
  orderPlanOrders: document.querySelector("#order-plan-orders"),
  orderPlanTotal: document.querySelector("#order-plan-total"),
  executionApprovalStatus: document.querySelector("#execution-approval-status"),
  orderHistory: document.querySelector("#order-history"),
  orderCount: document.querySelector("#order-count"),
  reconcileOrders: document.querySelector("#reconcile-orders"),
  cancelOrders: document.querySelector("#cancel-orders"),
  orderSyncStatus: document.querySelector("#order-sync-status"),
  riskMeta: document.querySelector("#risk-meta"),
  riskStatus: document.querySelector("#risk-status"),
  riskViolations: document.querySelector("#risk-violations"),
  researchMeta: document.querySelector("#research-meta"),
  researchItems: document.querySelector("#research-items"),
  operationStatus: document.querySelector("#operation-status"),
  operationSummary: document.querySelector("#operation-summary"),
  ordersEnabled: document.querySelector("#orders-enabled"),
  orderControlLabel: document.querySelector("#order-control-label"),
};

const number = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });
// The won has no subunit in practice, and FX-derived amounts carry decimals that
// only make the figure longer and harder to read.
const wonFormat = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
const money = (value, currency = "KRW") => {
  const amount = Number(value || 0);
  return currency === "KRW"
    ? `${wonFormat.format(amount)}원`
    : `${currency} ${number.format(amount)}`;
};
const quantity = (value) => `${number.format(Number(value || 0))}주`;
// What the order costs or returns, in won. `base_price` is the KRW price
// per share; `limit_price` is the same number for a KRX order.
const orderAmount = (order) =>
  Number(order?.base_price || order?.limit_price || 0)
  * Number(order?.quantity || 0);
function tradeTotals(buy, sell) {
  const parts = [];
  if (buy) parts.push(`총 매수 ${money(buy)}`);
  if (sell) parts.push(`총 매도 ${money(sell)}`);
  if (buy && sell) {
    const net = buy - sell;
    parts.push(`${net >= 0 ? "순매수" : "순매도"} ${money(Math.abs(net))}`);
  }
  return parts.join(" · ");
}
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
// Backend failures are worded for whoever has to fix them: they carry retry
// instructions aimed at the model, library text in English, and — when the risk
// engine gives up — every violation of the last attempt concatenated. Each entry
// below matches one of those and says what happened and what to do instead.
// Order matters: the first match wins, so narrower patterns come first.
const OPERATION_ERROR_RULES = [
  // 외부 서비스 연결
  [
    ["초당 거래건수", "KIS 요청이 몰려"],
    "KIS 조회 지연. 잠시 뒤 재시도.",
  ],
  [
    ["KIS API HTTP 5", "Gateway"],
    "KIS 서버 혼잡. 재시도 후에도 실패.",
  ],
  [
    ["KIS API에 연결할 수 없습니다"],
    "KIS 연결 실패. 인터넷 확인 후 재시도.",
  ],
  [
    ["Ollama API에 연결할 수 없습니다"],
    "AI 서버 연결 실패. Ollama 실행 확인 필요.",
  ],
  [
    ["Ollama 응답이 제한 시간", "AI 응답이 제한 시간"],
    "AI 응답 시간 초과. 재시도 후에도 응답 없음.",
  ],
  [
    ["공식 데이터 API"],
    "환율·금리 자료 수신 실패. 인터넷·방화벽 확인 필요.",
  ],
  // KIS가 예상과 다른 모양의 응답을 준 경우. 사용자가 고칠 수 있는 건 재시도뿐이다.
  [
    [
      "access_token이 없습니다",
      "output 객체가 없습니다",
      "주문번호가 없습니다",
      "KIS API가 유효한 JSON",
      "연속조회가 10회를 초과",
      "KIS API 요청을 완료하지 못했습니다",
    ],
    "KIS 응답 처리 실패. 잠시 뒤 재시도.",
  ],
  [
    ["허용되지 않는 주문 상태 전이", "허용되지 않는 체결 대조 상태 전이", "주문 상태가 예상과 달라"],
    "주문 상태 변경됨. 주문 탭에서 확인 후 재시도.",
  ],
  // AI 응답 형식
  [
    ["유효한 분석 JSON", "Ollama 분석"],
    "AI 응답 형식 오류 반복. 계획 중단.",
  ],
  // AI 제안 내용
  [
    ["허용된 투자 후보가 아닌 제안"],
    "AI가 후보 목록 밖 종목 제안 반복. 계획 중단.",
  ],
  [
    ["목표 포트폴리오가 비어 있습니다", "새 주문 계획에 사용할 목표 포트폴리오가 없습니다"],
    "실행 가능한 포트폴리오 생성 실패. 계획 중단.",
  ],
  [
    ["현재 보유 수량과 모두 같습니다"],
    "보유 수량과 동일한 계획 반복. 계획 중단.",
  ],
  [
    ["종목이 중복됐습니다"],
    "종목 중복 계획 반복. 계획 중단.",
  ],
  [
    ["합이 100%가 아닙니다"],
    "비중 합 불일치 반복. 계획 중단.",
  ],
  [
    ["시장 또는 통화가 계좌 정보와 다릅니다"],
    "계좌와 다른 시장·통화 정보. 계획 중단.",
  ],
  [
    ["원화 환산 주당 가격이 없습니다", "원화 환산 주당 가격이 없는"],
    "원화 환산 가격 없는 종목 있음. 계획 중단.",
  ],
  [
    ["위반 여부는 애플리케이션이 계산합니다"],
    "AI가 정책 준수를 단정하는 응답 반복. 계획 중단.",
  ],
  // 리스크 검사. 원문은 마지막 시도의 위반을 전부 이어 붙여 화면을 채운다.
  [
    ["리스크 검사를 통과하지 못해"],
    "안전 조건 미통과. 계획 중단. 설정에서 조건 확인.",
  ],
  // AI 서버 자체의 문제. 원문은 HTTP 코드나 스트리밍 형식 이야기를 한다.
  [
    [
      "Ollama API HTTP",
      "Ollama 서버가 일시적으로",
      "Ollama 연결이 응답 도중",
      "Ollama API가 유효한 JSON",
      "Ollama 스트리밍",
      "Ollama 응답에 분석 텍스트가 없습니다",
    ],
    "AI 서버 응답 오류. Ollama 상태 확인 필요.",
  ],
  [["Ollama 요청이 취소되었습니다"], "계획 생성 취소됨."],
  // 남은 AI 제안 검증 메시지. 원문은 모델에게 고치라고 쓴 지시문이다.
  [
    [
      "목표 포트폴리오 제안이 비어 있습니다",
      "목표 포트폴리오 제안은 review",
      "제안 없음 proposal",
      "목표 수량이 0 이상의 정수가 아닙니다",
      "허용 가격 변동률이 0과 1 사이가 아닙니다",
      "시장 또는 통화가 올바르지 않습니다",
      "제안 근거가 올바르지 않습니다",
      "확인되지 않은 출처가 있습니다",
    ],
    "AI 제안에 잘못된 값 있음. 계획 중단.",
  ],
  // 계좌 스냅샷
  [
    ["계좌 스냅샷을 읽을 수 없습니다", "스냅샷 수집 시각이 올바르지 않습니다"],
    "계좌 정보 읽기 실패. 계좌 동기화 필요.",
  ],
  [
    ["오래되었습니다. snapshot을 다시 실행하세요"],
    "계좌 정보 오래됨. 계좌 동기화 후 재시도.",
  ],
  // 화면이 서버에 잘못된 요청을 보냈을 때만 나온다. 사용자가 할 일은 하나뿐이다.
  [
    [
      "analysis_id가 필요합니다",
      "orders_enabled",
      "order_ids는",
      "application/json 요청만",
      "요청 본문 크기가",
    ],
    "요청 처리 실패. 새로고침 후 재시도.",
  ],
  // 정리 작업과 일반 연결 문제
  [
    ["Recovered stale planning operation"],
    "중단된 이전 계획 정리 완료.",
  ],
  [
    ["Remote end closed connection"],
    "연결 끊김. 잠시 뒤 재시도.",
  ],
  [
    ["WinError", "Failed to fetch"],
    "서비스 연결 지연. 자동 재확인 중.",
  ],
  [
    ["TimeoutError", "timed out", "제한시간"],
    "응답 시간 초과. 작업 종료됨.",
  ],
];

const friendlyOperationError = (error) => {
  const message = String(error || "");
  for (const [patterns, friendly] of OPERATION_ERROR_RULES) {
    if (patterns.some((pattern) => message.includes(pattern))) return friendly;
  }
  return message || "작업 실패. 잠시 뒤 재시도.";
};
let chartSnapshot = null;
let chartHistory = [];
let operationPollTimer = null;
let orderPollTimer = null;
let planWorkflowRequested = false;
let planWorkflowRetryCount = 0;
let riskPolicyValues = {};
let riskPolicyAppetite = "default";
let planSnapshot = null;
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

function isOverseasPosition(position) {
  return position.scope === "overseas"
    || Boolean(position.market && position.market !== "KRX" && position.currency !== "KRW");
}

function positionLabel(position) {
  const name = position.prdt_name || position.pdno || "보유 종목";
  const code = position.pdno && position.prdt_name && position.pdno !== position.prdt_name
    ? ` (${position.pdno})`
    : "";
  return `${name}${code}`;
}

/**
 * Break the account into slices, all in KRW so domestic and overseas compare.
 *
 * A held position is never dropped. If it cannot be valued — an overseas
 * holding with no quote or no FX rate — it is reported in `unvalued` instead of
 * vanishing, because a chart that quietly omits a holding is worse than one
 * that admits what it does not know. The denominator is the sum of the slices
 * actually drawn, so the wedges always add up to what is shown.
 */
function allocationBreakdown(snapshot) {
  const empty = { items: [], unvalued: [], total: 0 };
  if (!snapshot) return empty;
  const items = [];
  const unvalued = [];
  for (const position of snapshot.positions || []) {
    const quantity = Number(position.hldg_qty || 0);
    if (!Number.isFinite(quantity) || quantity === 0) continue;
    const overseas = isOverseasPosition(position);
    const value = Number(
      overseas ? position.krw_evaluation_amount : position.evlu_amt
    );
    if (!Number.isFinite(value) || value <= 0) {
      unvalued.push({ label: positionLabel(position), overseas });
      continue;
    }
    items.push({ label: positionLabel(position), value, overseas });
  }
  items.sort((left, right) => right.value - left.value);
  const cash = Number(snapshot.cash_evaluation_amount);
  if (Number.isFinite(cash) && cash > 0) {
    items.unshift({ label: "현금·예수금", value: cash, cash: true });
  }
  return {
    items,
    unvalued,
    total: items.reduce((sum, item) => sum + item.value, 0),
  };
}

function renderAllocationChart(snapshot) {
  const prepared = prepareCanvas(elements.allocationChart);
  elements.allocationLegend.replaceChildren();
  if (!prepared || !snapshot) return;
  const { context, width, height } = prepared;
  const palette = ["#176b45", "#d4a63d", "#267e95", "#8b5a2b", "#6d5a9b", "#bf5a64", "#557d42", "#697785"];
  const breakdown = allocationBreakdown(snapshot);
  const values = breakdown.items.map((item, index) => ({
    ...item,
    color: palette[index % palette.length],
  }));
  // Denominator is what is actually drawn, so the wedges cannot silently fail
  // to fill the ring when a holding could not be valued.
  const total = breakdown.total;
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
  for (const missing of breakdown.unvalued) {
    const legend = document.createElement("li");
    legend.className = "chart-legend-missing";
    const swatch = document.createElement("span");
    swatch.className = "chart-swatch chart-swatch-missing";
    const label = document.createElement("span");
    label.textContent = `${missing.label} 평가 확인 중`;
    const value = document.createElement("strong");
    value.textContent = missing.overseas ? "시세·환율 대기" : "시세 대기";
    legend.append(swatch, label, value);
    elements.allocationLegend.append(legend);
  }
  if (elements.allocationBasis) {
    elements.allocationBasis.textContent = breakdown.unvalued.length
      ? `국내·해외 원화 환산 · ${breakdown.unvalued.length}종목 평가 대기`
      : "국내·해외 원화 환산";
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
  context.font = '13px Inter, "Segoe UI", sans-serif';
  context.fillText("총 자산", centerX, centerY - 8);
  context.fillStyle = "#17211b";
  // The hole is what the label has to fit inside; a long amount at a fixed size
  // spilled over the ring, so shrink until it fits rather than clipping it.
  const holeWidth = (radius - lineWidth / 2) * 1.7;
  const amount = money(total);
  let fontSize = width < 300 ? 16 : 21;
  do {
    context.font = `700 ${fontSize}px Inter, "Segoe UI", sans-serif`;
    if (context.measureText(amount).width <= holeWidth) break;
    fontSize -= 1;
  } while (fontSize > 9);
  context.fillText(amount, centerX, centerY + 17);
  const spoken = [
    ...values.map((item) => `${item.label} ${money(item.value)}`),
    ...breakdown.unvalued.map((item) => `${item.label} 평가 확인 중`),
  ];
  elements.allocationChart.setAttribute(
    "aria-label",
    spoken.length ? spoken.join(", ") : "자산 구성 데이터 없음.",
  );
}

/** Short KRW for axis ticks — "1,250만" reads where "12,500,000원" does not fit. */
function compactWon(value) {
  const amount = Math.round(Number(value) || 0);
  const sign = amount < 0 ? "-" : "";
  const size = Math.abs(amount);
  const scaled = (divisor, unit) => {
    const scale = size / divisor;
    const text = scale >= 100 ? scale.toFixed(0) : scale.toFixed(1).replace(/\.0$/, "");
    return `${sign}${text}${unit}`;
  };
  if (size >= 100000000) return scaled(100000000, "억");
  if (size >= 10000) return scaled(10000, "만");
  return `${sign}${wonFormat.format(size)}`;
}

/**
 * Round axis bounds outward to a readable step.
 *
 * Drawing straight from min to max makes every series look identically dramatic
 * and gives ticks nobody can read, so the axis snaps to 1/2/2.5/5 x 10^n and the
 * line sits inside bounds the labels actually state.
 */
function niceAxis(minimum, maximum) {
  if (!(maximum > minimum)) {
    const step = Math.abs(maximum) > 0 ? Math.abs(maximum) * 0.05 : 1;
    return { lower: maximum - step, upper: maximum + step, ticks: [maximum - step, maximum, maximum + step] };
  }
  const rawStep = (maximum - minimum) / 2;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1, 2, 2.5, 5, 10]
    .map((multiple) => multiple * magnitude)
    .find((candidate) => candidate >= rawStep) || magnitude * 10;
  const lower = Math.floor(minimum / step) * step;
  const upper = Math.ceil(maximum / step) * step;
  const ticks = [];
  for (let index = 0; lower + step * index <= upper + step / 2; index += 1) {
    ticks.push(lower + step * index);
  }
  return { lower, upper, ticks };
}

/** A percentage, signed, at the precision the number actually carries. */
function percent(value, digits = 2) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "-";
  return `${amount >= 0 ? "+" : ""}${amount.toFixed(digits)}%`;
}

function percentPoint(value, digits = 2) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "-";
  return `${amount >= 0 ? "+" : ""}${amount.toFixed(digits)}%p`;
}

function shortDate(time) {
  return `${time.getMonth() + 1}/${time.getDate()}`;
}

/**
 * Name the sample being compared against.
 *
 * Two snapshots can land on the same local day, and "8/21 대비" on a point also
 * dated 8/21 reads as comparing something to itself, so fall back to the clock.
 */
function comparisonLabel(time, previous) {
  if (time.toDateString() !== previous.toDateString()) return shortDate(previous);
  return previous.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" });
}

/**
 * Draw the horizontal grid and its left-hand tick labels.
 *
 * Both charts need the same axis furniture but label it differently — won for
 * balances, percent for returns — so the formatter is the only difference.
 */
function drawAxis(context, { axis, y, left, right, format }) {
  context.textAlign = "right";
  context.textBaseline = "middle";
  for (const tick of axis.ticks) {
    const gridY = y(tick);
    const zero = Math.abs(tick) < 1e-9;
    context.beginPath();
    context.moveTo(left, gridY);
    context.lineTo(right, gridY);
    context.strokeStyle = zero ? "#b9c2bb" : "#e4e9e5";
    context.lineWidth = 1;
    context.stroke();
    context.fillStyle = "#66726a";
    context.fillText(format(tick), left - 8, gridY);
  }
  context.textBaseline = "alphabetic";
}

/**
 * Hover readouts for both charts.
 *
 * The charts are canvases, so there is nothing to hover; each render records
 * where it put its samples and the pointer handler looks the nearest one up.
 */
const chartHovers = new Map();

function hideChartTooltip() {
  if (elements.chartTooltip) elements.chartTooltip.hidden = true;
}

function showChartTooltip(canvas, sample) {
  const tooltip = elements.chartTooltip;
  if (!tooltip) return;
  tooltip.replaceChildren();
  for (const [index, line] of sample.lines.entries()) {
    const row = document.createElement("span");
    if (index === 0) row.className = "chart-tooltip-title";
    if (line.tone) row.classList.add(line.tone);
    row.textContent = line.text;
    tooltip.append(row);
  }
  tooltip.hidden = false;
  const bounds = canvas.getBoundingClientRect();
  const box = tooltip.getBoundingClientRect();
  const left = Math.min(
    Math.max(8, bounds.left + sample.x - box.width / 2),
    window.innerWidth - box.width - 8,
  );
  const above = bounds.top + sample.y - box.height - 12;
  tooltip.style.left = `${left}px`;
  tooltip.style.top = `${above < 8 ? bounds.top + sample.y + 16 : above}px`;
}

function registerChartHover(canvas, samples) {
  if (!canvas) return;
  chartHovers.set(canvas, samples);
  if (canvas.dataset.hoverBound) return;
  canvas.dataset.hoverBound = "true";
  const locate = (event) => {
    const known = chartHovers.get(canvas) || [];
    if (!known.length) return null;
    const offsetX = event.clientX - canvas.getBoundingClientRect().left;
    return known.reduce((best, sample) => {
      const distance = Math.abs(sample.x - offsetX);
      return !best || distance < best.distance ? { sample, distance } : best;
    }, null);
  };
  const clearHighlight = () => {
    hideChartTooltip();
    if (!canvas.dataset.highlight) return;
    delete canvas.dataset.highlight;
    renderCharts(chartSnapshot, chartHistory);
  };
  canvas.addEventListener("pointermove", (event) => {
    const nearest = locate(event);
    // Beyond half a slot the pointer is closer to nothing than to this sample.
    if (!nearest || nearest.distance > nearest.sample.reach) {
      clearHighlight();
      return;
    }
    const index = String(nearest.sample.index);
    if (canvas.dataset.highlight !== index) {
      canvas.dataset.highlight = index;
      renderCharts(chartSnapshot, chartHistory);
    }
    const current = chartHovers.get(canvas)[nearest.sample.index];
    if (current) showChartTooltip(canvas, current);
  });
  canvas.addEventListener("pointerleave", clearHighlight);
}

function highlightIndex(canvas) {
  const raw = canvas?.dataset.highlight;
  return raw === undefined ? null : Number(raw);
}

/** Oldest-first samples, with each point's change against the one before it. */
function trendSeries(history) {
  const points = [...history].reverse().map((item) => ({
    time: new Date(item.captured_at),
    value: Number(item.total_evaluation_amount || 0),
  }));
  for (const [index, point] of points.entries()) {
    const previous = index > 0 ? points[index - 1] : null;
    point.previous = previous;
    point.change = previous ? point.value - previous.value : null;
    point.changeRate = previous && previous.value > 0
      ? (point.value - previous.value) / previous.value * 100
      : null;
  }
  return points;
}

function renderTrendChart(history) {
  const prepared = prepareCanvas(elements.assetTrendChart);
  if (!prepared) return;
  const { context, width, height } = prepared;
  const points = trendSeries(history);
  if (points.length === 0) {
    elements.trendSummary.textContent = "수집 이력 없음";
    registerChartHover(elements.assetTrendChart, []);
    return;
  }
  const values = points.map((item) => item.value);
  const axis = niceAxis(Math.min(...values), Math.max(...values));
  const span = axis.upper - axis.lower || 1;
  context.font = '12px Inter, "Segoe UI", sans-serif';
  const labelWidth = Math.max(
    ...axis.ticks.map((tick) => context.measureText(compactWon(tick)).width),
  );
  const padding = { top: 16, right: 14, bottom: 26, left: Math.ceil(labelWidth) + 14 };
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const x = (index) => padding.left
    + (points.length === 1 ? plotWidth / 2 : plotWidth * index / (points.length - 1));
  const y = (value) => padding.top + plotHeight - ((value - axis.lower) / span) * plotHeight;
  drawAxis(context, {
    axis,
    y,
    left: padding.left,
    right: width - padding.right,
    format: compactWon,
  });
  context.beginPath();
  points.forEach((point, index) => {
    if (index === 0) context.moveTo(x(index), y(point.value));
    else context.lineTo(x(index), y(point.value));
  });
  context.strokeStyle = "#176b45";
  context.lineWidth = 2.5;
  context.stroke();
  const active = highlightIndex(elements.assetTrendChart);
  // Dots per sample turn into a solid smear once the history is long, but the
  // hovered one is always worth marking.
  for (const [index, point] of points.entries()) {
    const focused = index === active;
    if (points.length > 40 && !focused) continue;
    context.beginPath();
    context.arc(x(index), y(point.value), focused ? 5 : 3, 0, Math.PI * 2);
    context.fillStyle = focused ? "#176b45" : "#ffffff";
    context.fill();
    context.strokeStyle = "#176b45";
    context.lineWidth = 2;
    context.stroke();
  }
  context.fillStyle = "#66726a";
  context.font = '12px Inter, "Segoe UI", sans-serif';
  context.textAlign = "left";
  context.fillText(points[0].time.toLocaleDateString("ko-KR"), padding.left, height - 7);
  if (points.length > 1) {
    context.textAlign = "right";
    context.fillText(
      points.at(-1).time.toLocaleDateString("ko-KR"),
      width - padding.right,
      height - 7,
    );
  }
  registerChartHover(
    elements.assetTrendChart,
    points.map((point, index) => ({
      index,
      x: x(index),
      y: y(point.value),
      reach: points.length > 1 ? plotWidth / (points.length - 1) : plotWidth,
      lines: [
        { text: `${point.time.toLocaleDateString("ko-KR")} ${money(point.value)}` },
        point.changeRate === null
          ? { text: "비교할 이전 수집 없음" }
          : {
            text: `${comparisonLabel(point.time, point.previous.time)} 대비 ${percent(point.changeRate)}`
              + ` (${point.change >= 0 ? "+" : ""}${money(point.change)})`,
            tone: point.changeRate >= 0 ? "positive" : "negative",
          },
      ],
    })),
  );
  const latest = points.at(-1);
  const change = latest.value - points[0].value;
  elements.trendSummary.textContent = latest.changeRate === null
    ? `${points.length}회 · ${change >= 0 ? "+" : ""}${money(change)}`
    : `${points.length}회 · 직전 대비 ${percent(latest.changeRate)}`;
  elements.assetTrendChart.setAttribute(
    "aria-label",
    `${points[0].time.toLocaleDateString("ko-KR")}부터 ${latest.time.toLocaleDateString("ko-KR")}까지`
      + ` 총자산 변화 ${money(change)}, 세로축 ${compactWon(axis.lower)}에서 ${compactWon(axis.upper)}`,
  );
}

/**
 * Return on what was actually paid, as bars.
 *
 * Total assets is the wrong yardstick on a KIS paper account: overseas orders
 * draw on a separate virtual pool, so simply buying a foreign stock raises the
 * reported total without any gain. Cost basis cannot be inflated that way, so
 * this is the chart that answers "am I up or down". Snapshots whose cost basis
 * could not be established get no bar rather than a zero.
 */
/**
 * Oldest-first return readings, each carrying its move against the one before.
 *
 * The comparison skips over readings whose cost basis could not be established:
 * a gap of unknowns must not swallow the change across it.
 */
function returnSeries(history) {
  const samples = [...history].reverse().map((item) => {
    const rate = item.position_return_rate;
    return {
      time: new Date(item.captured_at),
      rate: rate === null || rate === undefined ? null : Number(rate) * 100,
      cost: item.position_cost_amount,
      previous: null,
      delta: null,
    };
  });
  let earlier = null;
  for (const sample of samples) {
    if (!Number.isFinite(sample.rate)) continue;
    sample.previous = earlier;
    sample.delta = earlier ? sample.rate - earlier.rate : null;
    earlier = sample;
  }
  return samples;
}

/**
 * Bars on a zero baseline, one slot per sample.
 *
 * Samples with no value keep their slot but get no bar, so the time axis stays
 * honest and a missing reading never reads as a flat zero. Returns null when
 * there is nothing to draw, leaving the summary to the caller.
 */
function renderBarChart(canvas, { samples, value, format, lines, emptyLabel }) {
  const prepared = prepareCanvas(canvas);
  if (!prepared) return null;
  const { context, width, height } = prepared;
  const measured = samples.filter((sample) => Number.isFinite(value(sample)));
  if (measured.length === 0) {
    registerChartHover(canvas, []);
    canvas.setAttribute("aria-label", emptyLabel);
    return null;
  }
  const values = measured.map(value);
  // Zero must be on the axis or bars either side of it cannot be compared.
  const axis = niceAxis(Math.min(0, ...values), Math.max(0, ...values));
  const span = axis.upper - axis.lower || 1;
  context.font = '12px Inter, "Segoe UI", sans-serif';
  const labelWidth = Math.max(
    ...axis.ticks.map((tick) => context.measureText(format(tick)).width),
  );
  const padding = { top: 16, right: 14, bottom: 26, left: Math.ceil(labelWidth) + 14 };
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const y = (amount) => padding.top + plotHeight - ((amount - axis.lower) / span) * plotHeight;
  const slot = plotWidth / samples.length;
  const barWidth = Math.max(3, Math.min(26, slot * 0.62));
  const centre = (index) => padding.left + slot * (index + 0.5);
  drawAxis(context, { axis, y, left: padding.left, right: width - padding.right, format });
  const baseline = y(0);
  const active = highlightIndex(canvas);
  for (const [index, sample] of samples.entries()) {
    const amount = value(sample);
    if (!Number.isFinite(amount)) continue;
    const gain = amount >= 0;
    // No movement is neither a gain nor a loss. Painting it green made a run of
    // unchanged readings read as a wall of rises.
    context.fillStyle = amount === 0 ? "#b9c2bb" : gain ? "#176b45" : "#b13a31";
    context.globalAlpha = active === null || active === index ? 1 : 0.45;
    // A flat 0.00 would otherwise draw nothing at all.
    const barHeight = Math.max(2, Math.abs(y(amount) - baseline));
    context.fillRect(
      centre(index) - barWidth / 2,
      gain ? baseline - barHeight : baseline,
      barWidth,
      barHeight,
    );
    context.globalAlpha = 1;
  }
  context.fillStyle = "#66726a";
  context.font = '12px Inter, "Segoe UI", sans-serif';
  context.textAlign = "left";
  context.fillText(samples[0].time.toLocaleDateString("ko-KR"), padding.left, height - 7);
  if (samples.length > 1) {
    context.textAlign = "right";
    context.fillText(
      samples.at(-1).time.toLocaleDateString("ko-KR"),
      width - padding.right,
      height - 7,
    );
  }
  registerChartHover(
    canvas,
    samples.map((sample, index) => ({
      index,
      x: centre(index),
      y: Number.isFinite(value(sample)) ? Math.min(y(value(sample)), baseline) : baseline,
      reach: slot / 2,
      lines: lines(sample),
    })),
  );
  return { axis, measured };
}

/**
 * Return on what was actually paid.
 *
 * Total assets is the wrong yardstick on a KIS paper account: overseas orders
 * draw on a separate virtual pool, so simply buying a foreign stock raises the
 * reported total without any gain. Cost basis cannot be inflated that way, so
 * this is the chart that answers "am I up or down".
 */
function renderReturnChart(samples) {
  const drawn = renderBarChart(elements.returnChart, {
    samples,
    value: (sample) => sample.rate,
    format: (tick) => percent(tick, 1),
    emptyLabel: "표시할 손익률이 없습니다.",
    lines: (sample) => [
      { text: sample.time.toLocaleDateString("ko-KR") },
      Number.isFinite(sample.rate)
        ? {
          text: `손익률 ${percent(sample.rate)}`,
          tone: sample.rate > 0 ? "positive" : sample.rate < 0 ? "negative" : "",
        }
        : { text: "투자원금 확인 불가" },
      ...(Number.isFinite(sample.rate) && sample.cost
        ? [{ text: `투자원금 ${money(sample.cost)}` }]
        : []),
    ],
  });
  if (!drawn) {
    elements.returnSummary.textContent = samples.length
      ? "투자원금을 확인할 수 없어 손익률을 낼 수 없습니다."
      : "수집 이력 없음";
    return;
  }
  const latest = drawn.measured.at(-1);
  const missing = samples.length - drawn.measured.length;
  elements.returnSummary.textContent = missing
    ? `최근 ${percent(latest.rate)} · ${missing}회 산출 불가`
    : `최근 ${percent(latest.rate)}`;
  elements.returnChart.setAttribute(
    "aria-label",
    `투자원금 대비 보유 손익률 ${drawn.measured.length}회, 최근 ${percent(latest.rate)},`
      + ` 세로축 ${percent(drawn.axis.lower, 1)}에서 ${percent(drawn.axis.upper, 1)}`,
  );
}

/**
 * How far the return moved since the reading before.
 *
 * Separate from the level chart because the two answer different questions: a
 * steady -10% and a -10% that just fell five points look identical there.
 */
function renderReturnChangeChart(samples) {
  const drawn = renderBarChart(elements.changeChart, {
    samples,
    value: (sample) => sample.delta,
    format: (tick) => percentPoint(tick, 1),
    emptyLabel: "표시할 손익률 증감이 없습니다.",
    lines: (sample) => [
      { text: sample.time.toLocaleDateString("ko-KR") },
      Number.isFinite(sample.delta)
        ? {
          text: `${comparisonLabel(sample.time, sample.previous.time)} 대비`
            + ` ${percentPoint(sample.delta)}`,
          tone: sample.delta > 0 ? "positive" : sample.delta < 0 ? "negative" : "",
        }
        // A missing bar has two different causes and they are not interchangeable.
        : !Number.isFinite(sample.rate)
          ? { text: "투자원금 확인 불가" }
          : { text: "비교할 이전 손익률 없음" },
      ...(Number.isFinite(sample.rate)
        ? [{ text: `손익률 ${percent(sample.rate)}` }]
        : []),
    ],
  });
  if (!drawn) {
    elements.changeSummary.textContent = samples.length
      ? "비교할 손익률 2회 이상 필요."
      : "수집 이력 없음";
    return;
  }
  const latest = drawn.measured.at(-1);
  const rises = drawn.measured.filter((sample) => sample.delta > 0).length;
  const falls = drawn.measured.filter((sample) => sample.delta < 0).length;
  // Same-day repeat collections move nothing; without this the counts look
  // like they lost samples.
  const flat = drawn.measured.length - rises - falls;
  elements.changeSummary.textContent = `최근 ${percentPoint(latest.delta)} · 상승 ${rises}`
    + ` · 하락 ${falls}${flat ? ` · 보합 ${flat}` : ""}`;
  elements.changeChart.setAttribute(
    "aria-label",
    `직전 수집 대비 손익률 증감 ${drawn.measured.length}회, 최근 ${percentPoint(latest.delta)},`
      + ` 세로축 ${percentPoint(drawn.axis.lower, 1)}에서 ${percentPoint(drawn.axis.upper, 1)}`,
  );
}

function renderCharts(snapshot, history) {
  chartSnapshot = snapshot;
  chartHistory = history;
  renderAllocationChart(snapshot);
  renderTrendChart(history);
  const returns = returnSeries(history);
  renderReturnChart(returns);
  renderReturnChangeChart(returns);
}

// A low per-symbol cap is also a floor on how many holdings a plan needs: at
// 10% of the account, spending 5,800,000 takes five of them. The app says so
// once a request has already failed, which is late - the number follows from
// the cap and the deposit alone, so it belongs beside the setting.
function positionCapNote(capRatio) {
  const total = Number(planSnapshot?.total_evaluation_amount || 0);
  const cash = Number(planSnapshot?.cash_evaluation_amount || 0);
  const cap = Number(capRatio || 0);
  if (!(total > 0) || !(cap > 0) || cap >= 1) return "";
  const perSymbol = total * cap;
  if (!(cash > 0)) return `한 종목에 최대 ${money(perSymbol)}`;
  const needed = Math.ceil(cash / perSymbol - 1e-9);
  return `한 종목에 최대 ${money(perSymbol)} · 예수금 ${money(cash)}을 다 쓰려면`
    + ` 최소 ${needed}종목이 필요합니다`;
}

function refreshPositionCapNote() {
  const note = document.querySelector("#risk-policy-position-note");
  if (note) note.textContent = positionCapNote(riskPolicyValues.max_position_weight);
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
    if (!response.ok) throw new Error(result.error || "계획 변수 저장 실패.");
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

    let note = null;
    if (field.key === "max_position_weight") {
      note = document.createElement("p");
      note.className = "risk-policy-note";
      note.id = "risk-policy-position-note";
      note.textContent = positionCapNote(riskPolicyValues[field.key]);
    }

    const update = (rawValue) => {
      const minimum = Math.max(field.min, Number(rawValue || 0));
      const numeric = field.max === undefined ? minimum : Math.min(field.max, minimum);
      if (range) range.value = String(numeric);
      input.value = String(numeric);
      riskPolicyValues[field.key] = field.type === "ratio"
        ? ratioFromPercent(numeric)
        : Math.round(numeric);
      if (note) note.textContent = positionCapNote(riskPolicyValues[field.key]);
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
    if (note) row.append(note);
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

function renderSnapshot(snapshot) {
  if (!snapshot) {
    elements.environment.textContent = "NO DATA";
    elements.statusLabel.textContent = "스냅샷 없음";
    elements.capturedAt.textContent = "KIS 잔고 저장 후 표시됨.";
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
    elements.costBasisNote.textContent = "";
    renderPositions(null);
    return;
  }

  elements.statusDot.className = "status-dot ready";
  elements.environment.textContent = snapshot.environment === "paper" ? "모의" : "실전";
  elements.statusLabel.textContent = "정상";
  elements.capturedAt.textContent = `최근 수집 ${new Date(snapshot.captured_at).toLocaleString("ko-KR")}`;
  elements.totalValue.textContent = money(snapshot.total_evaluation_amount);
  planSnapshot = snapshot;
  refreshPositionCapNote();
  const totalValue = Number(snapshot.total_evaluation_amount || 0);
  const totalProfit = Number(snapshot.evaluation_profit_loss || 0);
  const estimatedPrincipal = totalValue - totalProfit;
  const profitRate = estimatedPrincipal > 0 ? totalProfit / estimatedPrincipal * 100 : 0;
  elements.totalProfitLoss.textContent = money(totalProfit);
  elements.profitRate.textContent = `${number.format(profitRate)}%`;
  setProfitStyle(elements.totalProfitLoss, totalProfit);
  setProfitStyle(elements.profitRate, profitRate);
  // Cost basis is the only honest yardstick here: a paper account funds
  // overseas orders from a separate virtual pool, so the account seed cannot be
  // used to judge whether holdings are up or down.
  if (snapshot.position_cost_amount === null || snapshot.position_cost_amount === undefined) {
    elements.costBasisNote.textContent = snapshot.position_count > 0
      ? "투자원금 산출 대기 · 환율 확인 중"
      : "";
  } else {
    const holdingReturn = snapshot.position_return_rate === null
      || snapshot.position_return_rate === undefined
      ? null
      : Number(snapshot.position_return_rate) * 100;
    elements.costBasisNote.textContent = holdingReturn === null
      ? `투자원금 ${money(snapshot.position_cost_amount)}`
      : `투자원금 ${money(snapshot.position_cost_amount)} · 보유 수익률 ${number.format(holdingReturn)}%`;
  }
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
  const overseasPositionCount = snapshot.positions.filter((item) => (
    item.scope === "overseas" && Number(item.hldg_qty || 0) !== 0
  )).length;
  elements.overseasValueNote.textContent = overseasPositionCount > 0
    ? `${overseasPositionCount}종목`
    : "";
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

function renderOperations(latest, risk, analysis, planOptions = []) {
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
  const completionLabels = {
    monitor: "주문 상태 확인 완료.",
    "shadow-run": "AI 분석·주문 계획 준비 완료.",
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
    submitting_orders: "승인 주문 제출",
    completed: "완료",
    canceled: "취소됨",
  };

  if (!latest) {
    elements.operationStatus.textContent = "실행 없음";
    elements.operationStatus.className = "decision";
    elements.operationSummary.textContent = "실행 기록 없음.";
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

  elements.operationStatus.textContent = statusLabels[latest.status] || latest.status.toUpperCase();
  elements.operationStatus.className = `decision ${statusClasses[latest.status] || ""}`;
  if (latest.status === "canceled") {
    elements.operationSummary.textContent = "계획 생성 취소됨. 계좌와 자료는 다음 생성에 재사용.";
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
    if (latest.command === "shadow-run") {
      showAccountAction(
        `${stageLabels[latest.stage] || latest.stage} 중단 · ${friendlyError}`,
        "error",
        operationWorkflowStage[latest.stage] || "ollama",
      );
    }
  } else if (latest.status === "running") {
    elements.operationSummary.textContent = `${stageLabels[latest.stage] || latest.stage} 단계가 진행 중입니다.`;
    if (latest.command === "shadow-run") {
      showAccountAction(
        `새 주문 계획 · ${stageLabels[latest.stage] || latest.stage} 중`,
        "working",
        operationWorkflowStage[latest.stage] || "ollama",
      );
    }
  } else {
    const completion = completionLabels[latest.command] || "작업을 마쳤어요.";
    const planCommand = ["shadow-run", "automated-run"].includes(latest.command);
    const matchingAnalysis = analysis?.id === latest.analysis_id ? analysis : null;
    const proposalReady = matchingAnalysis?.result?.proposal?.status === "proposed";
    if (planCommand && !proposalReady) {
      const reason = matchingAnalysis?.result?.summary
        || "AI 분석 완료. 실행 가능한 포트폴리오 없음.";
      elements.operationStatus.textContent = "검토 필요";
      elements.operationStatus.className = "decision review";
      elements.operationSummary.textContent = `주문 계획 미생성 · ${reason}`;
      showAccountAction(
        `주문 계획 미생성 · ${reason}`,
        "error",
        "analysis",
      );
    } else {
      elements.operationSummary.textContent = completion;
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
          `주문 계획 중단 · ${reason || "리스크 기준 미통과."}`,
          "error",
          "plan",
        );
      } else {
        // A finished run is not the same as an approvable plan: the account
        // snapshot under it can age out while the run is still working, which
        // left this announcing a plan the approval panel had already dropped.
        const planOption = planOptions.find(
          (option) => option.analysis?.id === latest.analysis_id
        );
        if (planOption && planOption.approvable === false) {
          elements.operationStatus.textContent = "검토 필요";
          elements.operationStatus.className = "decision review";
          elements.operationSummary.textContent =
            `주문 계획 승인 불가 · ${planOption.unapprovable_reason}`;
          showAccountAction(
            `주문 계획 승인 불가 · ${planOption.unapprovable_reason}`,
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
  }

}

function renderList(container, items, mapItem = (item) => item) {
  container.replaceChildren();
  for (const item of items || []) {
    const row = document.createElement("li");
    row.textContent = mapItem(item);
    container.append(row);
  }
}

function renderAnalysis(analysis, planPositions) {
  if (!analysis) return;
  const result = analysis.result;
  elements.analysisMeta.textContent = new Date(analysis.created_at).toLocaleString("ko-KR");
  elements.analysisDecision.textContent = result.decision === "hold" ? "유지" : "변경 검토";
  elements.analysisDecision.className = `decision ${result.decision}`;
  elements.analysisSummary.textContent = result.summary;
  renderList(elements.analysisObservations, result.observations, (item) => `${item.title}: ${item.detail}`);
  renderList(elements.analysisRisks, result.risks);
  renderList(elements.analysisGaps, result.data_gaps);
  renderRequestUnderstanding(result.request_understanding);
  renderProposal(result.proposal, result.decision, planPositions);
}

// The application enforces exactly what the AI read out of the request, so the
// reader has to be able to see that reading and catch it when it is wrong.
const REQUEST_CONSTRAINT_LABELS = {
  cash_weight: "현금 비중",
  min_cash_weight: "현금 비중 하한",
  max_cash_weight: "현금 비중 상한",
  max_per_stock_weight: "개별주 종목당 상한",
  bucket_weight: "자산군 비중",
  country_stock_weight: "국가별 개별주 비중",
  symbol_weight: "종목 비중",
  max_symbol_weight: "종목 상한",
  symbol_quantity: "목표 수량",
  fill_remainder_with_cash: "나머지는 현금",
  only_requested_positions: "요청한 종목만 보유",
};

const REQUEST_TARGET_LABELS = {
  s_and_p_500: "S&P 500",
  short_term_bond_etf: "단기채 ETF",
  individual_stocks: "개별주",
  KR: "한국",
  US: "미국",
};

// Kinds that apply to the whole account rather than to one named thing. The
// model fills `target` on these anyway — it was seen copying the value into it,
// which rendered as "현금 비중 · 0.3 30%" — so the label decides, not the model.
const UNTARGETED_REQUEST_KINDS = new Set([
  "max_per_stock_weight",
  "fill_remainder_with_cash",
]);

// A cash constraint may name the currency it applies to, but the model was seen
// copying the value into that field instead ("target": "0.3"), so only a real
// currency code is shown.
const CURRENCY_CODE = /^[A-Za-z]{3}$/;

function requestConstraintText(item) {
  const label = REQUEST_CONSTRAINT_LABELS[item?.kind] || item?.kind || "";
  const cashKind = String(item?.kind || "").endsWith("cash_weight");
  const usable =
    item?.target
    && !UNTARGETED_REQUEST_KINDS.has(item?.kind)
    && (!cashKind || CURRENCY_CODE.test(item.target));
  const target = usable
    ? REQUEST_TARGET_LABELS[item.target] || String(item.target).toUpperCase()
    : "";
  const name = target ? `${label} · ${target}` : label;
  if (item?.kind === "fill_remainder_with_cash" || item?.kind === "only_requested_positions") {
    return name;
  }
  if (item?.kind === "symbol_quantity") return `${name} ${number.format(Number(item.value || 0))}주`;
  return `${name} ${percentFromRatio(item?.value)}%`;
}

function renderRequestUnderstanding(understanding) {
  const summary = String(understanding?.summary || "").trim();
  const constraints = Array.isArray(understanding?.constraints)
    ? understanding.constraints
    : [];
  if (!summary && !constraints.length) {
    elements.requestUnderstanding.hidden = true;
    elements.requestUnderstanding.textContent = "";
    return;
  }
  const parts = constraints.map(requestConstraintText).filter(Boolean);
  elements.requestUnderstanding.hidden = false;
  elements.requestUnderstanding.textContent = parts.length
    ? `AI가 이해한 요청 · ${summary} (적용: ${parts.join(", ")})`
    : `AI가 이해한 요청 · ${summary}`;
}

/**
 * What the proposal moves for one symbol, in won.
 *
 * The target is a holding, not an order, so the money involved is the gap
 * against what the account holds now - which is exactly the delta the order
 * draft turns into a BUY or a SELL. `base_price` is the KRW price per share
 * and equals `price` for a KRX symbol.
 */
function allocationTrade(targetQuantity, position) {
  if (!Number.isInteger(targetQuantity) || !position) return null;
  const marketData = position.market_data || {};
  const price = Number(marketData.base_price || marketData.price || 0);
  if (!(price > 0)) return null;
  const delta = targetQuantity - Number(position.hldg_qty || 0);
  return { delta, amount: Math.abs(delta) * price };
}

/**
 * The rows the target portfolio is made of, holdings it drops included.
 *
 * A holding the proposal does not name is sold off entirely, so leaving those
 * out would show a sell total that misses the largest sales on the page.
 */
function proposalRows(allocations, positions) {
  const named = new Set(allocations.map((allocation) => allocation.symbol));
  const dropped = [...positions.values()]
    .filter((position) => Number(position.hldg_qty || 0) > 0)
    .filter((position) => !named.has(position.pdno))
    .map((position) => ({
      symbol: position.pdno,
      market: position.market,
      currency: position.currency,
      target_quantity: 0,
      rationale: "목표 포트폴리오에 없어 전량 매도합니다.",
      source_urls: [],
    }));
  return [...allocations, ...dropped];
}

function renderProposal(proposal, decision, planPositions) {
  elements.proposalAllocations.replaceChildren();
  elements.proposalTotal.textContent = "";
  if (!proposal || proposal.status !== "proposed") {
    elements.proposalCash.textContent = "현재 배분 유지";
    const empty = document.createElement("li");
    empty.className = "proposal-empty";
    empty.textContent = decision === "hold"
      ? "현재 배분을 유지하며 실행할 주문은 없습니다."
      : "검토 결정 기록됨. 실행할 목표 수량 없음.";
    elements.proposalAllocations.append(empty);
    return;
  }
  elements.proposalCash.textContent = "정수 수량 기준 포트폴리오";
  // An amount is the distance from a specific account, so these are the
  // holdings this plan was built against - sent with the plan rather than read
  // off the newest snapshot, whose holdings may already have moved on.
  const positions = new Map(
    (planPositions || []).map((position) => [position.pdno, position])
  );
  let buy = 0;
  let sell = 0;
  for (const allocation of proposalRows(proposal.allocations, positions)) {
    const item = document.createElement("li");
    const instrument = document.createElement("strong");
    // Same reason the order rows carry one: a code is not a product, and the
    // plan's own snapshot is the only place the name lives.
    const named = positions.get(allocation.symbol);
    instrument.textContent = named?.prdt_name
      ? `${named.prdt_name} (${allocation.symbol})`
      : allocation.symbol;
    const market = document.createElement("span");
    market.textContent = `${allocation.market} · ${allocation.currency}`;
    const target = document.createElement("strong");
    target.textContent = Number.isInteger(allocation.target_quantity)
      ? `${quantity(allocation.target_quantity)} 목표`
      : `${number.format(Number(allocation.target_weight) * 100)}% · 이전 형식`;
    const trade = allocationTrade(
      allocation.target_quantity,
      positions.get(allocation.symbol)
    );
    if (trade) {
      const move = document.createElement("span");
      move.className = trade.delta ? "proposal-move" : "proposal-move is-flat";
      move.textContent = trade.delta
        ? `${trade.delta > 0 ? "매수" : "매도"} ${money(trade.amount)}`
        : "변동 없음";
      target.append(document.createElement("br"), move);
      if (trade.delta > 0) buy += trade.amount;
      else sell += trade.amount;
    }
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
  elements.proposalTotal.textContent = tradeTotals(buy, sell);
}

function portfolioPlanLabel(option, orders, latestAnalysisId) {
  const analysis = option?.analysis;
  const orderPlan = option?.order_plan;
  const executionApproval = option?.execution_approval;
  const planOrders = orderPlan
    ? orders.filter((order) => order.order_plan_id === orderPlan.id)
    : [];
  let status = "분석 결과";
  // One state used to win and the rest went unmentioned, so a plan where three
  // orders were canceled and two filled was labelled "체결 2건".
  if (executionApproval) status = `승인됨 · ${orderOutcomeLabel(planOrders)}`;
  else if (option?.proposal_approval) status = "승인 저장됨";
  else if (option?.approvable === false) {
    status = orderPlan?.status === "BLOCKED" ? "차단된 계획" : "만료된 계획";
  }
  else if (analysis?.id === latestAnalysisId) status = "새 계획 · 미승인";
  else status = "이전 미승인 계획";
  const createdAt = analysis?.created_at
    ? new Date(analysis.created_at).toLocaleString("ko-KR")
    : "";
  return `${status}${createdAt ? ` · ${createdAt}` : ""}`;
}

function orderOutcomeLabel(planOrders) {
  const counts = new Map();
  for (const order of planOrders) {
    const label = {
      RISK_APPROVED: "정규장 대기",
      SUBMITTING: "제출 중",
      SUBMITTED: "접수",
      PARTIALLY_FILLED: "부분 체결",
      CANCEL_REQUESTED: "취소 확인 중",
      FILLED: "체결",
      CANCELED: "취소",
      EXPIRED: "만료",
      REJECTED: "거부",
      UNKNOWN: "확인 필요",
    }[order.state] || order.state;
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  if (!counts.size) return "KIS 주문 미전송";
  return [...counts].map(([label, count]) => `${label} ${count}건`).join(" · ");
}

function selectPortfolioPlan(options, latestAnalysis, orders) {
  const latestId = Number(latestAnalysis?.id || 0) || null;
  const latestIsSelectable = options.some(
    (option) => option.analysis?.id === latestId
  );
  // Only treat the newest plan as handled once it can actually be selected. A
  // finished plan becomes the latest analysis a poll or two before it becomes an
  // approvable option, and claiming it early left the selector pinned to the
  // previous plan for good.
  if (latestId && latestIsSelectable && latestId !== newestPortfolioAnalysisId) {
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

// `unapprovableReason` is the server's own answer, not a second guess at it.
// This used to require the plan's snapshot to still be the newest one, and so
// refused every plan the moment a 계좌 동기화 landed - while the approval it was
// guarding would have rebuilt the draft against that newer snapshot and gone
// through.
function renderApproval(analysis, risk, approval, orderPlan, executionApproval, unapprovableReason, operation, orders = []) {
  const workflowRunning = ["shadow-run", "automated-run"].includes(operation?.command)
    && operation.status === "running";
  const cancellable = operation?.command === "shadow-run" && operation.status === "running";
  elements.buildOrderPlan.disabled = workflowRunning && !cancellable;
  elements.buildOrderPlan.dataset.analysisId = "";
  elements.buildOrderPlan.dataset.action = cancellable ? "cancel" : "refresh";
  elements.approvePortfolioChange.disabled = true;
  elements.approvePortfolioChange.dataset.analysisId = "";
  elements.approvePortfolioChange.textContent = "승인";
  // Every branch below writes the status text; clear the tone so a previous
  // render's colour cannot stick to an unrelated message.
  elements.approvalStatus.dataset.state = "";
  const proposal = analysis?.result?.proposal;
  const currentApproval = approval?.analysis_id === analysis?.id ? approval : null;
  const currentOrderPlan = currentApproval && orderPlan?.approval_id === currentApproval.id
    ? orderPlan
    : null;
  elements.buildOrderPlan.textContent = cancellable ? "생성 취소" : "계획 생성";
  if (!analysis || proposal?.status !== "proposed") {
    elements.approvalStatus.textContent = !analysis
      ? "승인할 포트폴리오 제안 없음."
      : analysis.result.decision === "hold"
        ? "유지 결정 · 실행할 주문 없음"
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
      const names = failedOrders
        .map((order) => `${order.symbol} ${order.side === "BUY" ? "매수" : "매도"}`)
        .join(", ");
      elements.approvalStatus.textContent =
        `주문 확인 필요 ${failedOrders.length}건 (${names}) · 주문 탭에서 확인해 주세요.`;
      elements.approvalStatus.dataset.state = "warning";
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
      elements.approvalStatus.dataset.state = "success";
    } else {
      elements.approvalStatus.textContent = "승인 처리 완료.";
      elements.approvalStatus.dataset.state = "success";
    }
    return;
  }
  if (unapprovableReason) {
    elements.approvalStatus.textContent = unapprovableReason;
    elements.approvalStatus.dataset.state = "error";
    return;
  }
  if (currentOrderPlan?.status === "BLOCKED") {
    elements.approvalStatus.textContent = "리스크 검사에서 차단됨. 승인되지 않음.";
    elements.approvalStatus.dataset.state = "error";
    return;
  }
  if (currentOrderPlan) {
    elements.approvalStatus.textContent = "이전 승인이 중간에 멈춤. 안전 검사 확인 후 완료 가능.";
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
    elements.approvalStatus.textContent = "이 제안에 대한 리스크 검사 통과 필요.";
    return;
  }
  elements.approvalStatus.textContent = "계획 생성 완료. 승인 시 기존 계획의 미전송 대기 주문 취소 및 계획 교체.";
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

function orderPlanTotals(orders) {
  let buy = 0;
  let sell = 0;
  for (const order of orders) {
    if (order.side === "BUY") buy += orderAmount(order);
    else sell += orderAmount(order);
  }
  return tradeTotals(buy, sell);
}

function renderOrderPlan(orderPlan, executionApproval, unapprovableReason, orders = []) {
  elements.orderPlanBlockers.replaceChildren();
  elements.orderPlanOrders.replaceChildren();
  elements.orderPlanTotal.textContent = "";
  const planOrders = orderPlan
    ? orders.filter((order) => order.order_plan_id === orderPlan.id)
    : [];
  if (!orderPlan) {
    elements.orderPlanMeta.textContent = "";
    elements.orderPlanStatus.textContent = "초안 없음";
    elements.orderPlanStatus.className = "decision";
    elements.executionApprovalStatus.textContent = "승인할 주문 초안 없음.";
    return;
  }

  const plan = orderPlan.plan || {};
  const blocked = orderPlan.status === "BLOCKED";
  const quantityPlanBlocked = (plan.blockers || []).some((message) =>
    String(message).includes("이전 비중 형식")
      || String(message).includes("목표 수량을 명시")
  );
  const stale = !executionApproval && Boolean(unapprovableReason);
  elements.orderPlanMeta.textContent = orderPlan.preview
    ? "승인 전 미리보기 · 저장되지 않음"
    : new Date(orderPlan.created_at).toLocaleString("ko-KR");
  const approved = executionApproval?.order_plan_id === orderPlan.id;
  elements.orderPlanStatus.textContent = approved ? "승인 완료"
    : quantityPlanBlocked ? "새 수량 계획 필요"
    : stale ? "갱신 필요"
    : blocked ? "주문 보류"
    : "주문 준비안";
  elements.orderPlanStatus.className = `decision ${approved ? "hold" : blocked || stale ? "blocked" : "review"}`;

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
    quantityValue.textContent = `${quantity(order.quantity)} · ${money(orderAmount(order))}`;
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
  elements.orderPlanTotal.textContent = orderPlanTotals(plan.orders || []);

  if (executionApproval?.order_plan_id === orderPlan.id) {
    // Saying "KIS 주문 미전송" outright was true only while the orders were
    // still waiting. This card is now the record of a past approval too, so it
    // has to report where those orders actually ended up.
    elements.executionApprovalStatus.textContent = [
      `실행 승인 완료 · ${new Date(executionApproval.approved_at).toLocaleString("ko-KR")}`,
      orderOutcomeLabel(planOrders),
    ].filter(Boolean).join(" · ");
    return;
  }
  if (stale) {
    elements.executionApprovalStatus.textContent = unapprovableReason;
    return;
  }
  if (blocked) {
    elements.executionApprovalStatus.textContent = quantityPlanBlocked
      ? "목표 수량이 빠진 제안은 주문으로 만들지 않음. 새 계획 생성 필요."
      : orderPlan.preview
      ? "미리보기에서 차단 사유 확인됨. 미승인."
      : "통합 승인 중 주문 계획이 차단됐습니다.";
    return;
  }
  if (orderPlan.preview) {
    elements.executionApprovalStatus.textContent = "미리보기 완료 · 미승인 · 미저장.";
    return;
  }
  elements.executionApprovalStatus.textContent = "승인 시 내부 주문 생성. KIS 전송은 별도 단계.";
}

// Orders in these states are still moving, so the page must keep refreshing
// and offer a way out until they reach a terminal state.
const LIVE_ORDER_STATES = new Set([
  "RISK_APPROVED",
  "SUBMITTING",
  "SUBMITTED",
  "PARTIALLY_FILLED",
  "CANCEL_REQUESTED",
]);
// Neither in flight nor finished: the app could not establish what the broker
// did with these, so they need a person to look.
const ATTENTION_ORDER_STATES = new Set(["UNKNOWN", "REJECTED"]);
// The user can only pull these back; SUBMITTING is mid-flight at the broker.
const CANCELLABLE_ORDER_STATES = new Set([
  "RISK_APPROVED",
  "SUBMITTED",
  "PARTIALLY_FILLED",
]);

function liveOrders(orders) {
  return (orders || []).filter((order) => LIVE_ORDER_STATES.has(order.state));
}

/**
 * Say what actually happened to an order the app could not resolve.
 *
 * "확인 필요" on its own sends the user looking for a problem with nothing to
 * find. An `UNKNOWN` order stopped mid-submission; whether the broker ever saw
 * it is the whole question, and a missing order number is the strongest signal
 * available that it did not.
 */
function attentionNote(order) {
  if (order.state === "REJECTED") {
    return "KIS가 주문 거부. 계좌 상태·주문 조건 확인 필요.";
  }
  if (order.state !== "UNKNOWN") return "";
  return "KIS 전송 중 응답 끊김. 접수 여부 미확인."
    + " 「체결 동기화」를 누르면 KIS 주문내역을 조회해,"
    + " 접수됐으면 실제 상태로 바꾸고 접수되지 않았으면 종료 처리합니다.";
}

function renderOrderHistory(orders) {
  elements.orderHistory.replaceChildren();
  const live = liveOrders(orders);
  const attention = (orders || []).filter((order) => ATTENTION_ORDER_STATES.has(order.state));
  // "확인 필요" is what the approval panel tells the user to come here for, so
  // the count has to be visible before they scroll a hundred rows.
  elements.orderCount.textContent = [
    `${orders.length}건`,
    live.length > 0 ? `진행 중 ${live.length}건` : "",
    attention.length > 0 ? `확인 필요 ${attention.length}건` : "",
  ].filter(Boolean).join(" · ");
  if (orders.length === 0) {
    const empty = document.createElement("li");
    empty.className = "order-empty";
    empty.textContent = "내부 주문 레코드 없음.";
    elements.orderHistory.append(empty);
    return;
  }
  const stateLabels = {
    RISK_APPROVED: "제출 대기",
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
    if (LIVE_ORDER_STATES.has(order.state)) {
      item.classList.add("order-live");
    }
    if (ATTENTION_ORDER_STATES.has(order.state)) {
      item.classList.add("order-attention");
    }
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
      order.name ? `${order.name} (${order.symbol})` : order.symbol,
      order.side === "BUY" ? "매수" : "매도",
      `${number.format(fill)} / ${number.format(Number(order.quantity || 0))}`,
      `${money(order.limit_price, order.currency)} 지정가${fillPrice}`,
      priceCheck,
      submissionSessionLabel(order),
    ];
    for (const value of values) {
      const span = document.createElement("span");
      span.textContent = value;
      item.append(span);
    }
    const note = attentionNote(order);
    if (note) {
      const explanation = document.createElement("span");
      explanation.className = "order-note";
      explanation.textContent = note;
      item.append(explanation);
    }
    if (CANCELLABLE_ORDER_STATES.has(order.state)) {
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "order-cancel";
      cancel.textContent = "취소";
      cancel.addEventListener("click", () => cancelOrders([order.id], cancel));
      item.append(cancel);
    }
    elements.orderHistory.append(item);
  }
}

async function cancelOrders(orderIds, trigger) {
  const many = !orderIds;
  const question = many
    ? "진행 중인 주문을 모두 취소할까요?"
    : "이 주문을 취소할까요?";
  if (!window.confirm(question)) return;
  if (trigger) trigger.disabled = true;
  elements.orderSyncStatus.textContent = "취소 요청 중";
  try {
    const response = await fetch("/api/orders/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(many ? {} : { order_ids: orderIds }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "주문 취소 실패.");
    const discarded = Number(result.discarded_order_count || 0);
    const requested = Number(result.cancel_requested_order_count || 0);
    const failed = (result.failed_orders || []).length;
    const parts = [];
    if (discarded) parts.push(`미전송 ${discarded}건 폐기`);
    if (requested) parts.push(`전송분 ${requested}건 취소 요청`);
    if (failed) parts.push(`실패 ${failed}건`);
    elements.orderSyncStatus.textContent = parts.length
      ? parts.join(" · ")
      : "취소할 주문이 없습니다";
  } catch (error) {
    elements.orderSyncStatus.textContent = friendlyOperationError(error.message);
  } finally {
    if (trigger) trigger.disabled = false;
    await loadDashboard();
  }
}

async function submitApprovedOrders() {
  elements.orderSyncStatus.textContent = "주문 전송 중";
  try {
    const response = await fetch("/api/orders/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "주문 전송 실패.");
    const submitted = (result.submitted_orders || []).length;
    if (submitted > 0) {
      elements.orderSyncStatus.textContent = `${submitted}건 전송 완료`;
    } else if (result.skipped_reason) {
      elements.orderSyncStatus.textContent = result.skipped_reason;
    } else {
      elements.orderSyncStatus.textContent = "전송 가능한 주문이 없습니다";
    }
  } catch (error) {
    // The monitor still retries on its own schedule, so this is not fatal.
    elements.orderSyncStatus.textContent = friendlyOperationError(error.message);
  }
}

function scheduleOrderPoll(orders) {
  // Submission happens in the background worker, so without this the page sits
  // silent while orders are actually being sent to the broker.
  const live = liveOrders(orders);
  elements.cancelOrders.hidden = live.length === 0;
  if (live.length === 0) {
    if (orderPollTimer) {
      window.clearTimeout(orderPollTimer);
      orderPollTimer = null;
    }
    return;
  }
  const waiting = live.filter((order) => order.state === "RISK_APPROVED").length;
  if (waiting > 0 && !elements.orderSyncStatus.textContent.includes("취소")) {
    // A waiting order is only sent while its exchange is open, and the app has
    // to be running at that moment. Saying "곧 전송" would be a promise the app
    // cannot keep for a market that opens after the user closes it.
    elements.orderSyncStatus.textContent =
      `${waiting}건 제출 대기 · 해당 시장 정규장에 앱이 켜져 있어야 전송됩니다`;
  }
  if (!orderPollTimer) {
    orderPollTimer = window.setTimeout(() => {
      orderPollTimer = null;
      loadDashboard();
    }, 3000);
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
  elements.riskMeta.textContent = `${scope} · ${new Date(evaluation.created_at).toLocaleString("ko-KR")}`;
  elements.riskStatus.textContent = evaluation.passed ? "통과" : "확인 필요";
  elements.riskStatus.className = `decision ${evaluation.passed ? "hold" : "blocked"}`;
  const violations = evaluation.violations || [];
  if (violations.length === 0) {
    const item = document.createElement("li");
    item.textContent = "모든 리스크 규칙 통과.";
    elements.riskViolations.append(item);
    return;
  }
  for (const violation of violations) {
    const item = document.createElement("li");
    item.textContent = violation.message;
    elements.riskViolations.append(item);
  }
}

function renderResearchContext(storedContext) {
  elements.researchItems.replaceChildren();
  if (!storedContext) {
    const empty = document.createElement("li");
    empty.className = "research-empty";
    empty.textContent = "연구 컨텍스트 없음.";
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

async function loadDashboard() {
  try {
    const [
      latestResponse,
      historyResponse,
      analysisResponse,
      portfolioPlansResponse,
      healthResponse,
      riskResponse,
      researchResponse,
      latestOperationResponse,
      ordersResponse,
      orderControlResponse,
      riskPolicyResponse,
    ] = await Promise.all([
      fetch("/api/snapshots/latest", { cache: "no-store" }),
      fetch("/api/snapshots?limit=20", { cache: "no-store" }),
      fetch("/api/analyses/latest", { cache: "no-store" }),
      fetch("/api/portfolio-plans?limit=20", { cache: "no-store" }),
      fetch("/api/health", { cache: "no-store" }),
      fetch("/api/risk/latest", { cache: "no-store" }),
      fetch("/api/research/latest", { cache: "no-store" }),
      fetch("/api/operations/latest", { cache: "no-store" }),
      fetch("/api/orders?limit=50", { cache: "no-store" }),
      fetch("/api/order-control", { cache: "no-store" }),
      fetch("/api/risk-policy", { cache: "no-store" }),
    ]);
    if (
      !latestResponse.ok
      || !historyResponse.ok
      || !analysisResponse.ok
      || !portfolioPlansResponse.ok
      || !healthResponse.ok
      || !riskResponse.ok
      || !researchResponse.ok
      || !latestOperationResponse.ok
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
    renderSnapshot(latest);
    renderCharts(latest, history);
    const selectedPlan = selectPortfolioPlan(portfolioPlans, analysis, orders);
    const selectedAnalysis = selectedPlan?.analysis || null;
    const selectedRisk = selectedPlan?.risk || (
      selectedAnalysis?.id === analysis?.id ? risk : null
    );
    const selectedApproval = selectedPlan?.proposal_approval || null;
    const selectedOrderPlan = selectedPlan?.order_plan || null;
    const selectedExecutionApproval = selectedPlan?.execution_approval || null;
    renderAnalysis(selectedAnalysis, selectedPlan?.positions);
    renderHealth(await healthResponse.json());
    renderRiskEvaluation(selectedRisk);
    renderResearchContext(await researchResponse.json());
    renderOperations(
      latestOperation,
      risk,
      analysis,
      portfolioPlans,
    );
    renderApproval(
      selectedAnalysis,
      selectedRisk,
      selectedApproval,
      selectedOrderPlan,
      selectedExecutionApproval,
      selectedPlan?.unapprovable_reason || "",
      latestOperation,
      orders,
    );
    if (!selectedPlan && analysis) {
      elements.analysisDecision.textContent = "새 계획 필요";
      elements.analysisDecision.className = "decision review";
      elements.analysisSummary.textContent = "기존 계획 만료 또는 종료됨. 새 계획 생성 필요.";
      elements.approvalStatus.textContent = "승인 가능한 계획 없음. 새 계획 생성 필요.";
    }
    renderOrderPlan(
      selectedOrderPlan,
      selectedExecutionApproval,
      selectedPlan?.unapprovable_reason || "",
      orders,
    );
    renderOrderHistory(orders);
    renderOrderControl(orderControl, selectedPlan, orders);
    scheduleOrderPoll(orders);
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
          `주문 계획 중단 · ${reason || "리스크 기준 미통과."}`,
          "error",
          "plan",
        );
        elements.approvalStatus.textContent = "리스크 검사에서 중단됨. 위 진행 상태에서 사유 확인.";
      } else if (analysis.result?.proposal?.status === "proposed") {
        const response = await fetch("/api/order-plans/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ analysis_id: analysis.id }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "주문 계획 계산 실패.");
        renderOrderPlan(result, null, "");
        const previewBlockers = result.plan?.blockers || [];
        if (result.status === "BLOCKED") {
          elements.approvePortfolioChange.disabled = true;
          showAccountAction(
            "계획 생성 완료 · 승인 전 확인 필요",
            "error",
            "plan",
          );
          elements.approvalStatus.textContent = `승인 전 해결이 필요합니다. ${previewBlockers.join(" · ")}`;
        } else {
          showAccountAction(
            `계획 생성 완료 · ${actionTime()}`,
            "success",
            "plan",
          );
          elements.approvalStatus.textContent = "계획 미리보기 준비됨. 확인 후 승인 가능.";
        }
      } else {
        showAccountAction(
          "분석 완료 · 필요한 주문 없음",
          "success",
          "plan",
        );
        elements.approvalStatus.textContent = "필요한 주문 없음.";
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
          "진행 상태 연결 끊김. 재확인 중.",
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
// Tabs are a horizontally snapping track, so a swipe and a tab press are the
// same gesture to the browser: both just scroll the track. That keeps the
// touch behavior native instead of reimplementing drag handling.
const tabTrack = document.querySelector("#tab-track");
const tabButtons = [...document.querySelectorAll(".tab-button")];

/**
 * Size the track to the panels on screen.
 *
 * Flex items all inherit the tallest sibling's height, so without this the
 * short tabs inherit the long order history's scroll length and the user
 * scrolls through hundreds of blank pixels on every other tab. The taller of
 * the two panels straddling a swipe wins, so nothing is ever clipped mid-drag.
 */
function syncTrackHeight() {
  // Without ResizeObserver the height would go stale as data loads and clip the
  // panel, so leave the track at its natural height instead.
  if (!tabTrack || !window.ResizeObserver) return;
  const left = tabTrack.scrollLeft;
  const right = left + tabTrack.clientWidth;
  let tallest = 0;
  for (const panel of tabTrack.querySelectorAll(".tab-panel")) {
    if (panel.offsetLeft + panel.offsetWidth <= left + 1) continue;
    if (panel.offsetLeft >= right - 1) continue;
    tallest = Math.max(tallest, panel.offsetHeight);
  }
  if (tallest > 0) tabTrack.style.height = `${tallest}px`;
  // Focusing something inside a clipped off-screen panel can still scroll the
  // track vertically; snap it back so the visible panel never drifts.
  tabTrack.scrollTop = 0;
}

function activateTab(panel, { scroll = true } = {}) {
  for (const button of tabButtons) {
    const active = button.dataset.panel === panel;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", String(active));
  }
  if (!scroll) return;
  const target = tabTrack?.querySelector(`.tab-panel[data-panel="${panel}"]`);
  // Jump rather than animate: mandatory scroll snapping silently cancels a
  // programmatic smooth scroll, which left tab presses doing nothing at all.
  if (target) tabTrack.scrollLeft = target.offsetLeft;
  syncTrackHeight();
}

for (const button of tabButtons) {
  button.addEventListener("click", () => activateTab(button.dataset.panel));
}

if (tabTrack) {
  let tabScrollFrame = null;
  tabTrack.addEventListener("scroll", () => {
    if (tabScrollFrame) window.cancelAnimationFrame(tabScrollFrame);
    tabScrollFrame = window.requestAnimationFrame(() => {
      tabScrollFrame = null;
      hideChartTooltip();
      const panels = [...tabTrack.querySelectorAll(".tab-panel")];
      const nearest = panels.reduce((best, panel) => {
        const distance = Math.abs(panel.offsetLeft - tabTrack.scrollLeft);
        return !best || distance < best.distance ? { panel, distance } : best;
      }, null);
      syncTrackHeight();
      if (nearest) {
        activateTab(nearest.panel.dataset.panel, { scroll: false });
        // The charts live in a panel that may have been zero-width while
        // hidden, so they need a redraw once it is actually on screen.
        renderCharts(chartSnapshot, chartHistory);
      }
    });
  }, { passive: true });
  // Panels grow as data arrives, so the height cannot be measured just once.
  if (window.ResizeObserver) {
    const observer = new ResizeObserver(syncTrackHeight);
    for (const panel of tabTrack.querySelectorAll(".tab-panel")) observer.observe(panel);
  }
  syncTrackHeight();
}

// The tooltip is positioned against the canvas's viewport box, so any scroll
// leaves it pointing at nothing.
window.addEventListener("scroll", hideChartTooltip, { passive: true });

let resizeFrame = null;
window.addEventListener("resize", () => {
  if (resizeFrame) window.cancelAnimationFrame(resizeFrame);
  resizeFrame = window.requestAnimationFrame(() => {
    hideChartTooltip();
    renderCharts(chartSnapshot, chartHistory);
    syncTrackHeight();
  });
});
elements.syncAccount.addEventListener("click", async () => {
  elements.syncAccount.disabled = true;
  elements.syncAccount.classList.add("is-loading");
  elements.syncAccount.setAttribute("aria-busy", "true");
  showSyncFeedback("동기화 중", "working");
  elements.statusDot.className = "status-dot warning";
  elements.statusLabel.textContent = "KIS 계좌 동기화 중";
  elements.capturedAt.textContent = "국내·해외 잔고 조회 중.";
  try {
    const response = await fetch("/api/account/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계좌 동기화 실패.");
    if (!await loadDashboard()) throw new Error("동기화한 계좌 정보 표시 실패.");
    showSyncFeedback(`완료 · ${actionTime()}`, "success");
  } catch (error) {
    elements.statusDot.className = "status-dot error";
    elements.statusLabel.textContent = "동기화 지연";
    elements.capturedAt.textContent = "마지막 확인 계좌 정보 표시 중.";
    showSyncFeedback("잠시 후 다시 시도", "error");
  } finally {
    elements.syncAccount.disabled = false;
    elements.syncAccount.classList.remove("is-loading");
    elements.syncAccount.removeAttribute("aria-busy");
  }
});
elements.cancelOrders.addEventListener("click", () => {
  cancelOrders(null, elements.cancelOrders);
});

/**
 * Say what the sync actually concluded.
 *
 * Settling one interrupted submission used to report "0/1건 대조", because an
 * UNKNOWN order counts as active but never counts as matched. That reads as a
 * failure at the exact moment the thing the user was stuck on got resolved.
 */
function reconcileSummary(result) {
  const settled = Number(result.settled_unknown_count || 0);
  const parts = [];
  if (Number(result.closed_unknown_count) > 0) {
    parts.push(`확인 필요 ${result.closed_unknown_count}건 · KIS 미접수 확인, 종료`);
  }
  if (Number(result.adopted_unknown_count) > 0) {
    parts.push(`확인 필요 ${result.adopted_unknown_count}건 · KIS 접수 확인`);
  }
  const compared = Math.max(0, Number(result.active_order_count || 0) - settled);
  if (compared > 0) {
    parts.push(`${result.matched_order_count}/${compared}건 대조`);
  }
  if (Number(result.expired_order_count) > 0) {
    parts.push(`만료 ${result.expired_order_count}건`);
  }
  return parts.length ? parts.join(" · ") : "대조할 주문 없음";
}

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
    elements.orderSyncStatus.textContent = reconcileSummary(result);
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
    if (!response.ok) throw new Error("주문 제어 상태 변경 실패.");
    await loadDashboard();
  } catch {
    elements.ordersEnabled.checked = !elements.ordersEnabled.checked;
  } finally {
    elements.ordersEnabled.disabled = false;
  }
});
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
    if (!response.ok) throw new Error(result.error || "계획 생성 취소 실패.");
    elements.approvalStatus.textContent = "진행 중인 AI 결과 폐기 중.";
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
    if (!policySaved) throw new Error("계획 변수 저장 실패.");
    showAccountAction("계획 생성 · Ollama 확인 중", "working", "ollama");
    const response = await fetch("/api/operations/shadow-run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_request: elements.aiPlanRequest.value.trim() }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계획 생성 시작 실패.");
    planWorkflowRequested = true;
    planWorkflowRetryCount = 0;
    elements.buildOrderPlan.disabled = false;
    elements.buildOrderPlan.dataset.action = "cancel";
    elements.buildOrderPlan.textContent = "생성 취소";
    elements.approvalStatus.textContent = "계좌 확인 후 계획 생성 중.";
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
    elements.approvalStatus.textContent = "최신 계획 정보 확인 중.";
    await loadDashboard();
    return;
  }
  elements.approvePortfolioChange.disabled = true;
  elements.approvePortfolioChange.textContent = "승인 중";
  elements.approvalStatus.textContent = "승인 저장 중.";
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
    const message = orderCount
      ? `${Number(result.superseded_order_count || 0) > 0 ? `기존 미전송 주문 ${result.superseded_order_count}건 취소 · ` : ""}승인 완료 · 내부 주문 ${orderCount}건 생성 · 시장별 정규장 전송 대기`
      : "승인 완료 · 실행할 주문 없음";
    elements.approvePortfolioChange.textContent = "승인 완료";
    elements.approvalStatus.textContent = message;
    showAccountAction(message, "success", "plan");
    if (orderCount) {
      // Without this the background worker would sit on the approved orders for
      // up to a poll interval, leaving the screen silent while nothing visible
      // happens. Every submission guard still runs server-side.
      await submitApprovedOrders();
    }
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
