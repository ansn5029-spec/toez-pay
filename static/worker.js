/* 토오즈 급여명세서 — 근무자 화면 (이름 + 4자리 PIN · 30분 단위 근무 입력 · 내 명세서만) */
(function () {
  "use strict";
  var T = window.TZ;
  var $ = T.$, esc = T.esc, won = T.won, fmtH = T.fmtH;
  var MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

  var state = {
    month: MONTH_RE.test(sessionStorage.getItem("toez_payroll_worker_month") || "") ? sessionStorage.getItem("toez_payroll_worker_month") : "2027-01",
    me: null,
    data: null,
    slip: null
  };

  // ---------- 30분 단위 시간 선택 (06:00 ~ 24:00 · 휴게시간 없음) ----------
  function fillTimeOptions(sel, defaultVal) {
    var html = [];
    for (var h = 6; h <= 23; h++) {
      var hh = String(h).padStart(2, "0");
      ["00", "30"].forEach(function (mm) {
        var v = hh + ":" + mm;
        html.push('<option value="' + v + '"' + (v === defaultVal ? " selected" : "") + ">" + v + "</option>");
      });
    }
    html.push('<option value="24:00"' + (defaultVal === "24:00" ? " selected" : "") + ">24:00</option>");
    sel.innerHTML = html.join("");
  }

  function minutesOf(t) {
    if (!t) return 0;
    var p = t.split(":").map(Number);
    return p[0] * 60 + p[1];
  }

  function updatePreview() {
    var dStr = $("inDate").value;
    var dow = T.dowOf(dStr);
    var pill = $("inDow");
    pill.textContent = T.dowFull(dow);
    pill.classList.toggle("sun", dow === "일");
    var diff = minutesOf($("inEnd").value) - minutesOf($("inStart").value);
    var h = diff > 0 ? diff / 60 : 0;
    $("previewHours").textContent = h > 0 ? fmtH(h) : "시간 확인 필요";
  }

  // ---------- 화면 전환 ----------
  function showLogin() {
    state.me = null;
    state.data = null;
    $("loginView").classList.remove("hidden");
    $("workerView").classList.add("hidden");
    $("monthNav").classList.add("hidden");
    $("loginPin").value = "";
  }

  function showApp() {
    $("loginView").classList.add("hidden");
    $("workerView").classList.remove("hidden");
    $("monthNav").classList.remove("hidden");
    $("loginError").classList.add("hidden");
    $("whoName").textContent = state.me.name + " 님";
    renderMonthLabel();
  }

  function renderMonthLabel() {
    $("monthLabel").textContent = T.fmtMonthDot(state.month);
    var d = $("inDate");
    if (!d.value || d.value.slice(0, 7) !== state.month) {
      d.value = state.month + "-01";
    }
    updatePreview();
  }

  function setMonth(ym) {
    state.month = ym;
    sessionStorage.setItem("toez_payroll_worker_month", ym);
    renderMonthLabel();
    loadMonth();
  }

  // ---------- 데이터 ----------
  function loadMonth() {
    if (!state.me) return Promise.resolve();
    return T.api("/api/worker/shifts?month=" + encodeURIComponent(state.month)).then(function (data) {
      state.data = data;
      renderShifts();
      renderPayslipCard();
    }).catch(function (err) {
      if (err.status === 401) {
        showLogin();
      } else {
        T.toast(err.message);
      }
    });
  }

  function renderShifts() {
    var list = state.data ? state.data.shifts : [];
    $("shiftCountNote").textContent = list.length + "건";
    if (!list.length) {
      $("myShiftList").innerHTML = '<div class="empty">아직 ' + esc(state.data ? state.data.month_ko : T.fmtMonthKo(state.month)) + '에 제출한 근무 기록이 없어요.</div>';
      return;
    }
    $("myShiftList").innerHTML = list.map(function (s) {
      var cls = s.status === "approved" ? "b-ok" : s.status === "rejected" ? "b-bad" : "b-warn";
      var txt = s.status === "approved" ? "승인 완료" : s.status === "rejected" ? "반려됨" : "승인 대기";
      return '<div class="row">' +
        '<div class="row-top">' +
          '<div>' +
            '<div class="row-main">' + esc(s.date) + ' (' + esc(s.dow) + ') · ' + esc(s.start) + '~' + esc(s.end) + '</div>' +
            '<div class="row-sub">' + esc(fmtH(s.hours)) + '</div>' +
          '</div>' +
          '<span class="badge ' + cls + '">' + txt + '</span>' +
        '</div>' +
      '</div>';
    }).join("");
  }

  function renderPayslipCard() {
    var data = state.data;
    var badge = $("finalBadge");
    var box = $("payslipBox");
    if (!data) { box.innerHTML = ""; return; }
    if (data.finalized) {
      badge.className = "badge b-ok";
      badge.textContent = "최종 승인 완료";
    } else {
      badge.className = "badge b-neutral";
      badge.textContent = "최종 승인 대기";
    }
    if (data.payslip_ready) {
      box.innerHTML = '' +
        '<div class="row row-tap" id="openMySlipBtn" role="button" tabindex="0">' +
          '<div class="row-top">' +
            '<div>' +
              '<div class="row-main">' + esc(data.month_ko) + ' 급여명세서 도착</div>' +
              '<div class="row-sub">실수령액 확인 · 눌러서 상세 명세서 열기</div>' +
            '</div>' +
            '<strong>' + esc(won(data.payslip_net)) + '원 ›</strong>' +
          '</div>' +
        '</div>';
      $("openMySlipBtn").addEventListener("click", openSlip);
      return;
    }
    if (data.finalized) {
      box.innerHTML = '<div class="preview-bar"><span class="card-note">이번 달에는 공개할 급여명세서가 없어요. (승인된 근무가 없거나 시급이 아직 입력되지 않았어요)</span></div>';
    } else {
      box.innerHTML = '<div class="preview-bar"><span class="card-note">사장님이 최종 승인하면 급여명세서가 여기에 열려요.</span></div>';
    }
  }

  function openSlip() {
    T.api("/api/worker/payslip?month=" + encodeURIComponent(state.month)).then(function (res) {
      var slip = res.payslip;
      state.slip = slip;
      $("slipModalHeading").textContent = (state.me ? state.me.name + " · " : "") + T.fmtMonthKo(state.month) + " 명세서";
      $("slipModalDoc").innerHTML = T.renderPayslipDoc(slip);
      var text = T.buildPayslipText(slip);
      var wrap = $("slipCopyWrap");
      if (text) {
        $("slipCopyArea").value = text;
        wrap.classList.remove("hidden");
      } else {
        $("slipCopyArea").value = "";
        wrap.classList.add("hidden");
      }
      $("slipOverlay").classList.add("open");
    }).catch(function (err) {
      if (err.status === 401) showLogin();
      T.toast(err.message);
      loadMonth();
    });
  }

  function closeSlip() { $("slipOverlay").classList.remove("open"); }

  // ---------- 이벤트 ----------
  $("loginForm").addEventListener("submit", function (e) {
    e.preventDefault();
    var name = $("loginName").value.trim();
    var pin = $("loginPin").value.trim();
    var errBox = $("loginError");
    errBox.classList.add("hidden");
    if (!name) { errBox.textContent = "이름을 입력해 주세요."; errBox.classList.remove("hidden"); $("loginName").focus(); return; }
    if (!/^\d{4}$/.test(pin)) { errBox.textContent = "PIN은 숫자 4자리로 입력해 주세요."; errBox.classList.remove("hidden"); $("loginPin").focus(); return; }
    T.api("/api/worker/login", { method: "POST", body: { name: name, pin: pin } }).then(function (res) {
      state.me = { name: res.name };
      showApp();
      $("loginPin").value = "";
      T.toast(res.registered ? res.name + " 님, 등록됐어요!" : res.name + " 님, 어서 오세요");
      return loadMonth();
    }).catch(function (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    });
  });

  $("shiftForm").addEventListener("submit", function (e) {
    e.preventDefault();
    var date = $("inDate").value;
    var start = $("inStart").value;
    var end = $("inEnd").value;
    if (!T.dowOf(date)) { T.toast("근무 날짜를 선택해 주세요"); return; }
    if (minutesOf(end) <= minutesOf(start)) { T.toast("퇴근 시간은 출근 시간보다 늦어야 해요"); return; }
    var btn = e.target.querySelector('button[type="submit"]');
    if (btn) btn.disabled = true;
    T.api("/api/worker/shifts", { method: "POST", body: { date: date, start: start, end: end } })
      .then(function () {
        T.toast("근무 기록이 제출됐어요!");
        var m = date.slice(0, 7);
        if (m !== state.month) setMonth(m); else loadMonth();
      })
      .catch(function (err) {
        if (err.status === 401) { showLogin(); return; }
        T.toast(err.message);
      })
      .then(function () { if (btn) btn.disabled = false; });
  });

  $("logoutBtn").addEventListener("click", function () {
    T.api("/api/worker/logout", { method: "POST", body: {} }).catch(function () {}).then(function () {
      showLogin();
      T.toast("로그아웃했어요");
    });
  });

  $("prevMonth").addEventListener("click", function () { setMonth(T.shiftMonth(state.month, -1)); });
  $("nextMonth").addEventListener("click", function () { setMonth(T.shiftMonth(state.month, 1)); });
  ["inDate", "inStart", "inEnd"].forEach(function (id) {
    $(id).addEventListener("input", updatePreview);
    $(id).addEventListener("change", updatePreview);
  });
  $("closeSlipBtn").addEventListener("click", closeSlip);
  $("slipOverlay").addEventListener("click", function (e) { if (e.target === $("slipOverlay")) closeSlip(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeSlip(); });

  // ---------- 시작 ----------
  fillTimeOptions($("inStart"), "11:00");
  fillTimeOptions($("inEnd"), "16:30");
  T.enableTapSelect($("slipCopyArea"));
  renderMonthLabel();

  T.api("/api/worker/me").then(function (res) {
    state.me = { name: res.name };
    showApp();
    return loadMonth();
  }).catch(function () {
    showLogin();
  });
})();
