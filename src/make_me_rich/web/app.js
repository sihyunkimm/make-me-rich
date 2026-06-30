const elements = {
  environment: document.querySelector("#environment"),
  statusDot: document.querySelector("#status-dot"),
  statusLabel: document.querySelector("#status-label"),
  capturedAt: document.querySelector("#captured-at"),
  totalValue: document.querySelector("#total-value"),
  profitLoss: document.querySelector("#profit-loss"),
  positionCount: document.querySelector("#position-count"),
  positions: document.querySelector("#positions"),
  emptyState: document.querySelector("#empty-state"),
  history: document.querySelector("#history"),
  historyCount: document.querySelector("#history-count"),
  refresh: document.querySelector("#refresh"),
};

const number = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });
const money = (value, currency = "KRW") => {
  const amount = number.format(Number(value || 0));
  return currency === "KRW" ? `${amount}원` : `${currency} ${amount}`;
};
const quantity = (value) => `${number.format(Number(value || 0))}주`;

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
    createCell(row, money(item.evlu_amt, item.currency));
    const profitCell = createCell(row, money(item.evlu_pfls_amt, item.currency));
    setProfitStyle(profitCell, item.evlu_pfls_amt);
    const rateCell = createCell(row, `${number.format(Number(item.evlu_pfls_rt || 0))}%`);
    setProfitStyle(rateCell, item.evlu_pfls_rt);
    elements.positions.append(row);
  }

  if (snapshot && positions.length === 0) {
    const row = document.createElement("tr");
    const cell = createCell(row, "현재 보유 종목이 없습니다.");
    cell.colSpan = 8;
    cell.className = "muted";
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
    elements.profitLoss.textContent = "-";
    elements.positionCount.textContent = "-";
    renderPositions(null);
    return;
  }

  elements.statusDot.className = "status-dot ready";
  elements.environment.textContent = snapshot.environment === "paper" ? "모의" : "실전";
  elements.statusLabel.textContent = "정상";
  elements.capturedAt.textContent = `최근 수집 ${new Date(snapshot.captured_at).toLocaleString("ko-KR")}`;
  elements.totalValue.textContent = money(snapshot.total_evaluation_amount);
  elements.profitLoss.textContent = money(snapshot.evaluation_profit_loss);
  setProfitStyle(elements.profitLoss, snapshot.evaluation_profit_loss);
  elements.positionCount.textContent = `${snapshot.position_count}개`;
  renderPositions(snapshot);
}

async function loadDashboard() {
  elements.refresh.disabled = true;
  try {
    const [latestResponse, historyResponse] = await Promise.all([
      fetch("/api/snapshots/latest", { cache: "no-store" }),
      fetch("/api/snapshots?limit=20", { cache: "no-store" }),
    ]);
    if (!latestResponse.ok || !historyResponse.ok) throw new Error("API request failed");
    renderSnapshot(await latestResponse.json());
    renderHistory(await historyResponse.json());
  } catch {
    elements.statusDot.className = "status-dot error";
    elements.statusLabel.textContent = "연결 오류";
    elements.capturedAt.textContent = "로컬 API 응답을 확인할 수 없습니다.";
  } finally {
    elements.refresh.disabled = false;
  }
}

elements.refresh.addEventListener("click", loadDashboard);
loadDashboard();
