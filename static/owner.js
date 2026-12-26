/* 토오즈 급여명세서 — 사장님 화면 (OWNER_PIN · 승인/반려 · 시급·공제 · 주휴 체크 · 월별 명세서 · 최종 승인) */
(function () {
  "use strict";
  var T = window.TZ;
  var $ = T.$, esc = T.esc, won = T.won, fmtH = T.fmtH;
  var MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

  var state = {
    month: MONTH_RE.test(sessionStorage.getItem("toez_payroll_owner_month") || "") ? sessionStorage.getItem("toez_payroll_owner_month") : "2027-01",
    sub: sessionStorage.getItem("toez_payroll_owner_sub") === "slips" ? "slips" : "manage",
    data: null,
    slip: null,
    slipWorkerId: sessionStorage.getItem("toez_payroll_owner_staff") || "",
    modal: null
  };

  // ---------- 확인 시트 ----------
  var confirmResolver = null;
  function confirmDialog(opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      confirmResolver = resolve;
      $("confirmTitle").textContent = opts.title || "확인";
      $("confirmMsg").textContent = opts.message || "";
      $("confirmOk").textContent = opts.okText || "확인";
      $("confirmOk").className = "btn btn-sm " + (opts.danger === false ? "btn-soft" : "btn-bad");
      $("confirmOverlay").classList.add("open");
    });
  }
  function closeConfirm(result) {
    $("confirmOverlay").classList.remove("open");
    var r = confirmResolver;
    confirmResolver = null;
    if (r) r(result);
  }
  $("confirmOk").addEventListener("click", function () { closeConfirm(true); });
  $("confirmCancel").addEventListener("click", function () { closeConfirm(false); });
  $("confirmOverlay").addEventListener("click", function (e) { if (e.target === $("confirmOverlay")) closeConfirm(false); });

  // ---------- 로그인 / 화면 전환 ----------
  function showLogin() {
    state.data = null;
    state.slip = null;
    $("ownerView").classList.add("hidden");
    $("loginView").classList.remove("hidden");
    $("monthNav").classList.add("hidden");
    $("ownerPin").value = "";
  }

  function showApp() {
    $("loginView").classList.add("hidden");
    $("ownerView").classList.remove("hidden");
    $("monthNav").classList.remove("hidden");
    $("loginError").classList.add("hidden");
  }

  function renderHeader() {
    $("monthLabel").textContent = T.fmtMonthDot(state.month);
  }

  function setMonth(ym) {
    state.month = ym;
    sessionStorage.setItem("toez_payroll_owner_month", ym);
    state.slip = null;
    renderHeader();
    loadState();
  }

  // ---------- 데이터 ----------
  function loadState() {
    return T.api("/api/owner/state?month=" + encodeURIComponent(state.month)).then(function (data) {
      state.data = data;
      if (!state.data) return;
      showApp();
      renderHeader();
      renderManage();
      renderSub();
      if (state.sub === "slips") return loadSlip(); else return renderSlips();
    }).catch(function (err) {
      if (err.status === 401) { showLogin(); return; }
      T.toast(err.message);
    });
  }

  function ensureSlipWorker() {
    var ids = state.data.staff.map(function (st) { return String(st.id); });
    if (ids.length && ids.indexOf(String(state.slipWorkerId)) === -1) {
      state.slipWorkerId = ids[0];
      sessionStorage.setItem("toez_payroll_owner_staff", state.slipWorkerId);
    }
  }

  function loadSlip() {
    ensureSlipWorker();
    if (!state.slipWorkerId) {
      state.slip = null;
      return renderSlips();
    }
    return T.api("/api/owner/payslip/" + encodeURIComponent(state.slipWorkerId) + "?month=" + encodeURIComponent(state.month))
      .then(function (res) {
        state.slip = res.payslip;
        renderSlips();
      })
      .catch(function (err) {
        if (err.status === 401) { showLogin(); return; }
        T.toast(err.message);
      });
  }

  // ---------- 렌더: 근무 · 승인 ----------
  function renderManage() {
    var data = state.data;
    if (!data) return;
    var sum = data.summary;

    $("summaryTitle").textContent = data.month_ko + " 급여 요약";
    $("heroTotal").textContent = won(sum.net);
    $("statHours").textContent = (Number.isInteger(sum.hours) ? sum.hours : Number(Number(sum.hours).toFixed(2))) + "h";
    $("statWeekly").textContent = won(sum.weekly) + "원";
    $("statDeduct").textContent = sum.deduct > 0 ? "-" + won(sum.deduct) + "원" : "0원";

    var badge = $("finalBadge");
    if (data.final.approved) {
      badge.className = "badge b-ok";
      badge.textContent = "최종 승인 완료";
      $("finalActionBox").innerHTML = '<button type="button" class="btn btn-soft" id="toggleFinalBtn">최종 승인 취소 (수정하기)</button>';
    } else {
      badge.className = "badge b-neutral";
      badge.textContent = "미확정";
      $("finalActionBox").innerHTML = '<button type="button" class="btn btn-key" id="toggleFinalBtn">' + esc(data.month_ko) + ' 급여 최종 승인 (명세서 공개)</button>';
    }
    $("toggleFinalBtn").addEventListener("click", onToggleFinal);

    // 승인 대기
    $("pendingCountNote").textContent = data.pending.length + "건";
    $("pendingList").innerHTML = data.pending.length ? data.pending.map(function (p) {
      return '<div class="row">' +
        '<div class="row-top">' +
          '<div>' +
            '<div class="row-main">' + esc(p.name) + ' · ' + esc(String(p.date).slice(5)) + '(' + esc(p.dow) + ')</div>' +
            '<div class="row-sub">' + esc(p.start) + '~' + esc(p.end) + ' · ' + esc(fmtH(p.hours)) + (p.over4 ? ' · 4시간 초과' : '') + '</div>' +
          '</div>' +
          '<div class="btn-group">' +
            '<button type="button" class="btn btn-bad btn-sm" data-reject="' + p.id + '">반려</button>' +
            '<button type="button" class="btn btn-ok btn-sm" data-approve="' + p.id + '">승인</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    }).join("") : '<div class="empty">승인 대기 중인 근무가 없어요.</div>';

    $("pendingList").querySelectorAll("[data-approve]").forEach(function (btn) {
      btn.addEventListener("click", function () { decideShift(btn.getAttribute("data-approve"), "approve"); });
    });
    $("pendingList").querySelectorAll("[data-reject]").forEach(function (btn) {
      btn.addEventListener("click", function () { decideShift(btn.getAttribute("data-reject"), "reject"); });
    });

    // 직원별 시급 · 공제 · 요약
    $("staffList").innerHTML = data.staff.length ? data.staff.map(function (st) {
      var wageBadge = st.wage_set
        ? '<span class="badge b-neutral">시급 ' + esc(won(st.wage)) + '원</span>'
        : '<span class="badge b-warn">첫 시급 입력 필요</span>';
      var subText = st.wage_set
        ? esc(st.count) + '건 · ' + esc(fmtH(st.hours)) + ' · 세전 ' + esc(won(st.gross)) + '원' + (st.deduct_amount > 0 ? ' · 공제 -' + esc(won(st.deduct_amount)) + '원' : '')
        : esc(st.count) + '건 · ' + esc(fmtH(st.hours)) + ' · 눌러서 시급 설정';
      return '<div class="row">' +
        '<div class="row-top">' +
          '<div class="row-tap staff-main" role="button" tabindex="0" data-edit-staff="' + st.id + '">' +
            '<div class="row-main">' + esc(st.name) + ' ' + wageBadge + '</div>' +
            '<div class="row-sub">' + subText + '</div>' +
          '</div>' +
          '<button type="button" class="btn btn-soft btn-sm" data-jump-slip="' + st.id + '">' + (st.wage_set ? esc(won(st.net)) + '원 ›' : '명세서 ›') + '</button>' +
        '</div>' +
        '<div class="row-actions">' +
          '<div class="btn-group" style="flex-wrap:wrap;">' +
            '<label class="chk-label"><input type="checkbox" class="chk" data-deduct="22" data-staff="' + st.id + '"' + (st.deduct_type === "22" ? " checked" : "") + '><span>2.2% 공제</span></label>' +
            '<label class="chk-label"><input type="checkbox" class="chk" data-deduct="4ins" data-staff="' + st.id + '"' + (st.deduct_type === "4ins" ? " checked" : "") + '><span>4대보험</span></label>' +
          '</div>' +
          '<button type="button" class="text-btn" data-edit-staff="' + st.id + '">' + (st.wage_set ? "시급 수정" : "첫 시급 입력") + '</button>' +
        '</div>' +
      '</div>';
    }).join("") : '<div class="empty">아직 등록된 직원이 없어요. 위 [+ 직원 등록]을 눌러 첫 직원을 등록해 보세요.</div>';

    $("staffList").querySelectorAll("[data-edit-staff]").forEach(function (el) {
      el.addEventListener("click", function () { openStaffModal("edit", el.getAttribute("data-edit-staff")); });
      el.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openStaffModal("edit", el.getAttribute("data-edit-staff")); }
      });
    });
    $("staffList").querySelectorAll("[data-jump-slip]").forEach(function (el) {
      el.addEventListener("click", function () { jumpToSlip(el.getAttribute("data-jump-slip")); });
    });
    $("staffList").querySelectorAll("[data-deduct]").forEach(function (chk) {
      chk.addEventListener("change", function () {
        var name = findStaff(chk.getAttribute("data-staff"));
        var kind = chk.getAttribute("data-deduct");
        setDeduction(chk.getAttribute("data-staff"), chk.checked ? kind : "none", name ? name.name : "");
      });
    });

    // 승인된 근무 · 주휴수당 체크
    $("approvedList").innerHTML = data.approved.length ? data.approved.map(function (a) {
      var payLine = a.wage_set
        ? '기본 ' + esc(won(a.base)) + '원' + (a.weekly_applied ? ' + 주휴 ' + esc(won(a.weekly)) + '원' : '')
        : '시급 미입력';
      var tail = a.over4
        ? '<label class="chk-label"><input type="checkbox" class="chk" data-weekly="' + a.id + '"' + (a.weekly_flag ? " checked" : "") + '><span>비고: 4시간 초과 · 주휴수당 체크</span></label>'
        : '<span class="badge b-neutral">4시간 이하</span>';
      return '<div class="row">' +
        '<div class="row-top">' +
          '<div>' +
            '<div class="row-main">' + esc(a.name) + ' · ' + esc(String(a.date).slice(5)) + '(' + esc(a.dow) + ') ' + esc(a.start) + '~' + esc(a.end) + '</div>' +
            '<div class="row-sub">' + esc(fmtH(a.hours)) + ' · ' + payLine + '</div>' +
          '</div>' +
          '<strong>' + esc(won(a.total)) + '원</strong>' +
        '</div>' +
        '<div class="row-actions">' +
          tail +
          '<button type="button" class="text-btn danger" data-del-shift="' + a.id + '">삭제</button>' +
        '</div>' +
      '</div>';
    }).join("") : '<div class="empty">승인된 근무 기록이 없어요.</div>';

    $("approvedList").querySelectorAll("[data-weekly]").forEach(function (chk) {
      chk.addEventListener("change", function () {
        var id = chk.getAttribute("data-weekly");
        T.api("/api/owner/shifts/" + id + "/weekly", { method: "POST", body: { weekly_pay: chk.checked } })
          .then(function () {
            T.toast(chk.checked ? "주휴수당 추가 계산됨" : "주휴수당 제외됨");
            loadState();
          })
          .catch(function (err) { T.toast(err.message); loadState(); });
      });
    });
    $("approvedList").querySelectorAll("[data-del-shift]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-del-shift");
        confirmDialog({ title: "근무 기록을 삭제할까요?", message: "삭제한 근무 기록은 되돌릴 수 없어요.", okText: "삭제" }).then(function (ok) {
          if (!ok) return;
          T.api("/api/owner/shifts/" + id, { method: "DELETE" })
            .then(function () { T.toast("근무 기록을 삭제했어요"); loadState(); })
            .catch(function (err) { T.toast(err.message); loadState(); });
        });
      });
    });
  }

  function findStaff(id) {
    if (!state.data) return null;
    for (var i = 0; i < state.data.staff.length; i++) {
      if (String(state.data.staff[i].id) === String(id)) return state.data.staff[i];
    }
    return null;
  }

  // ---------- 동작: 승인/반려 · 공제 · 최종 승인 ----------
  function decideShift(id, action) {
    T.api("/api/owner/shifts/" + id + "/decide", { method: "POST", body: { action: action } })
      .then(function () {
        T.toast(action === "approve" ? "근무 기록을 승인했어요" : "근무 기록을 반려했어요");
        loadState();
      })
      .catch(function (err) { T.toast(err.message); loadState(); });
  }

  function setDeduction(workerId, type, label) {
    return T.api("/api/owner/workers/" + workerId + "/deduction", { method: "POST", body: { month: state.month, type: type } })
      .then(function () {
        var msg = type === "22" ? "2.2% 공제 적용" : type === "4ins" ? "4대보험 공제 적용" : "공제 해제";
        T.toast((label ? label + " · " : "") + msg);
        return loadState();
      })
      .catch(function (err) { T.toast(err.message); return loadState(); });
  }

  function onToggleFinal() {
    var data = state.data;
    if (data.final.approved) {
      confirmDialog({
        title: "최종 승인을 취소할까요?",
        message: data.month_ko + " 급여명세서가 근무자 화면에서 다시 숨겨져요. 수정 후 다시 최종 승인하면 돼요.",
        okText: "승인 취소"
      }).then(function (ok) {
        if (!ok) return;
        T.api("/api/owner/final", { method: "POST", body: { month: state.month, approve: false } })
          .then(function () { T.toast("최종 승인을 취소했어요"); loadState(); })
          .catch(function (err) { T.toast(err.message); });
      });
      return;
    }
    var unset = data.staff.filter(function (st) { return !st.wage_set && st.hours > 0; });
    var warnings = [];
    if (data.pending.length) warnings.push("승인 대기 " + data.pending.length + "건");
    if (unset.length) warnings.push("시급 미입력 " + unset.map(function (st) { return st.name; }).join(", "));
    var doFinal = function () {
      T.api("/api/owner/final", { method: "POST", body: { month: state.month, approve: true } })
        .then(function () { T.toast("최종 승인 완료! 근무자가 명세서를 볼 수 있어요"); loadState(); })
        .catch(function (err) { T.toast(err.message); });
    };
    if (warnings.length) {
      confirmDialog({
        title: data.month_ko + " 급여를 최종 승인할까요?",
        message: warnings.join(", ") + " 상태예요. 그래도 최종 승인하면 지금 금액으로 근무자에게 명세서가 공개돼요.",
        okText: "최종 승인",
        danger: false
      }).then(function (ok) { if (ok) doFinal(); });
    } else {
      doFinal();
    }
  }

  function jumpToSlip(id) {
    state.slipWorkerId = String(id);
    sessionStorage.setItem("toez_payroll_owner_staff", state.slipWorkerId);
    state.sub = "slips";
    sessionStorage.setItem("toez_payroll_owner_sub", "slips");
    renderSub();
    window.scrollTo(0, 0);
    loadSlip();
  }

  // ---------- 직원 등록 / 시급·공제 모달 ----------
  function openStaffModal(mode, id) {
    var st = mode === "edit" ? findStaff(id) : null;
    if (mode === "edit" && !st) return;
    state.modal = { mode: mode, id: st ? st.id : null };
    $("staffModalTitle").textContent = mode === "new" ? "직원 등록 · 첫 시급 입력" : st.name + " · 시급 · 공제 설정";
    $("smName").value = mode === "new" ? "" : st.name;
    $("smName").readOnly = mode !== "new";
    $("smWage").value = (mode === "edit" && st.wage_set) ? st.wage : "";
    $("staffWageWarn").classList.toggle("hidden", !(mode === "edit" && !st.wage_set));
    var dedType = mode === "edit" ? st.deduct_type : "none";
    $("smDed22").checked = dedType === "22";
    $("smDed4ins").checked = dedType === "4ins";
    $("smDeductField").classList.toggle("hidden", mode === "new");
    $("smExtraActions").classList.toggle("hidden", mode === "new");
    $("smSaveBtn").textContent = mode === "new" ? "직원 등록" : "시급 저장";
    $("staffOverlay").classList.add("open");
    setTimeout(function () { (mode === "new" ? $("smName") : $("smWage")).focus(); }, 80);
  }

  function closeStaffModal() {
    $("staffOverlay").classList.remove("open");
    state.modal = null;
  }

  function saveStaffModal() {
    if (!state.modal) return;
    var name = $("smName").value.trim();
    var wageRaw = $("smWage").value.trim();
    var wage = wageRaw === "" ? null : Number(wageRaw);
    if (state.modal.mode === "new") {
      if (!name) { T.toast("직원 이름을 입력해 주세요"); $("smName").focus(); return; }
      if (wage !== null && (!/^\d+$/.test(wageRaw) || wage < 1000)) { T.toast("시급은 1,000원 이상 숫자로 입력해 주세요"); $("smWage").focus(); return; }
      T.api("/api/owner/workers", { method: "POST", body: { name: name, wage: wage } })
        .then(function () {
          closeStaffModal();
          T.toast(name + " 님을 등록했어요");
          return loadState();
        })
        .catch(function (err) { T.toast(err.message); });
      return;
    }
    if (wage === null || !/^\d+$/.test(wageRaw) || wage < 1000) { T.toast("시급은 1,000원 이상 숫자로 입력해 주세요"); $("smWage").focus(); return; }
    var st = findStaff(state.modal.id);
    if (!st) return;
    var newDed = $("smDed22").checked ? "22" : ($("smDed4ins").checked ? "4ins" : "none");
    var p = T.api("/api/owner/workers/" + st.id + "/wage", { method: "POST", body: { wage: wage } });
    if (newDed !== st.deduct_type) {
      p = p.then(function () {
        return T.api("/api/owner/workers/" + st.id + "/deduction", { method: "POST", body: { month: state.month, type: newDed } });
      });
    }
    p.then(function () {
      closeStaffModal();
      T.toast(st.name + " 시급 " + won(wage) + "원 저장 완료");
      return loadState();
    }).catch(function (err) { T.toast(err.message); });
  }

  function resetPinOfModal() {
    if (!state.modal || state.modal.mode !== "edit") return;
    var st = findStaff(state.modal.id);
    if (!st) return;
    confirmDialog({
      title: st.name + " 님의 PIN을 초기화할까요?",
      message: "지금 로그인된 기기는 자동 로그아웃되고, 직원이 이름과 새 4자리 PIN으로 다시 로그인하면 돼요.",
      okText: "PIN 초기화"
    }).then(function (ok) {
      if (!ok) return;
      T.api("/api/owner/workers/" + st.id + "/reset-pin", { method: "POST", body: {} })
        .then(function (res) {
          closeStaffModal();
          T.toast(res.message || "PIN을 초기화했어요");
          return loadState();
        })
        .catch(function (err) { T.toast(err.message); });
    });
  }

  // ---------- 렌더: 월별 급여명세서 ----------
  function renderSub() {
    var isManage = state.sub !== "slips";
    $("subManage").classList.toggle("active", isManage);
    $("subSlips").classList.toggle("active", !isManage);
    $("manageWrap").classList.toggle("hidden", !isManage);
    $("slipsWrap").classList.toggle("hidden", isManage);
  }

  function renderSlips() {
    var data = state.data;
    if (!data) return;
    $("slipsTitle").textContent = data.month_ko + " 월별 급여명세서";
    var xlsBtn = $("exportExcelBtn");
    if (xlsBtn) xlsBtn.href = "/api/owner/export.xlsx?month=" + encodeURIComponent(data.month);
    var sb = $("slipsStatus");
    if (data.final.approved) {
      sb.className = "badge b-ok";
      sb.textContent = "최종 승인 완료";
    } else {
      sb.className = "badge b-neutral";
      sb.textContent = "미확정 (미리보기)";
    }

    ensureSlipWorker();
    $("slipStaffChips").innerHTML = data.staff.map(function (st) {
      return '<button type="button" class="chip' + (String(st.id) === String(state.slipWorkerId) ? " active" : "") + '" data-slip-chip="' + st.id + '">' + esc(st.name) + (st.wage_set ? "" : " · 시급 미입력") + '</button>';
    }).join("");
    $("slipStaffChips").querySelectorAll("[data-slip-chip]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.slipWorkerId = String(btn.getAttribute("data-slip-chip"));
        sessionStorage.setItem("toez_payroll_owner_staff", state.slipWorkerId);
        state.slip = null;
        renderSlips();
        loadSlip();
      });
    });

    if (!data.staff.length) {
      $("slipDoc").innerHTML = '<div class="empty">아직 등록된 직원이 없어요. [근무 · 승인]에서 [+ 직원 등록]을 눌러 주세요.</div>';
      $("slipCopyWrap").classList.add("hidden");
      $("printSlipBtn").disabled = true;
      $("slipActionNote").textContent = "";
      return;
    }
    if (String(state.slipWorkerId) !== String(state.slip && state.slip.worker_id)) {
      // 선택한 직원의 명세서를 아직 불러오지 않았으면 빈 상태로 둔다
      if (!state.slip) {
        $("slipDoc").innerHTML = '<div class="empty">급여명세서를 불러오는 중…</div>';
      }
    }
    if (state.slip) {
      $("slipDoc").innerHTML = T.renderPayslipDoc(state.slip);
      var text = T.buildPayslipText(state.slip);
      if (text) {
        $("slipCopyArea").value = text;
        $("slipCopyWrap").classList.remove("hidden");
      } else {
        $("slipCopyArea").value = "";
        $("slipCopyWrap").classList.add("hidden");
      }
      var ready = !!state.slip.available;
      $("printSlipBtn").disabled = !ready;
      $("printSlipBtn").style.opacity = ready ? "1" : ".45";
      $("slipActionNote").textContent = ready ? (data.final.approved ? "최종 승인본 인쇄" : "최종 승인 전 미리보기") : "";
    }
  }

  // ---------- 이벤트 바인딩 ----------
  $("loginForm").addEventListener("submit", function (e) {
    e.preventDefault();
    var pin = $("ownerPin").value.trim();
    var errBox = $("loginError");
    errBox.classList.add("hidden");
    if (!pin) { errBox.textContent = "사장님 PIN을 입력해 주세요."; errBox.classList.remove("hidden"); return; }
    T.api("/api/owner/login", { method: "POST", body: { pin: pin } }).then(function () {
      $("ownerPin").value = "";
      T.toast("사장님 화면에 오신 걸 환영해요");
      return loadState();
    }).catch(function (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    });
  });

  $("ownerLogoutBtn").addEventListener("click", function () {
    T.api("/api/owner/logout", { method: "POST", body: {} }).catch(function () {}).then(function () {
      showLogin();
      T.toast("로그아웃했어요");
    });
  });

  $("subManage").addEventListener("click", function () {
    if (state.sub === "manage") return;
    state.sub = "manage";
    sessionStorage.setItem("toez_payroll_owner_sub", "manage");
    renderSub();
    window.scrollTo(0, 0);
  });
  $("subSlips").addEventListener("click", function () {
    if (state.sub === "slips") return;
    state.sub = "slips";
    sessionStorage.setItem("toez_payroll_owner_sub", "slips");
    renderSub();
    window.scrollTo(0, 0);
    loadSlip();
  });

  $("prevMonth").addEventListener("click", function () { setMonth(T.shiftMonth(state.month, -1)); });
  $("nextMonth").addEventListener("click", function () { setMonth(T.shiftMonth(state.month, 1)); });

  $("addStaffBtn").addEventListener("click", function () { openStaffModal("new"); });
  $("staffCloseBtn").addEventListener("click", closeStaffModal);
  $("staffOverlay").addEventListener("click", function (e) { if (e.target === $("staffOverlay")) closeStaffModal(); });
  $("smSaveBtn").addEventListener("click", saveStaffModal);
  $("smResetPinBtn").addEventListener("click", resetPinOfModal);
  $("smJumpSlipBtn").addEventListener("click", function () {
    if (!state.modal) return;
    var id = state.modal.id;
    closeStaffModal();
    jumpToSlip(id);
  });
  $("smDed22").addEventListener("change", function () { if ($("smDed22").checked) $("smDed4ins").checked = false; });
  $("smDed4ins").addEventListener("change", function () { if ($("smDed4ins").checked) $("smDed22").checked = false; });
  document.querySelectorAll("[data-quick-wage]").forEach(function (btn) {
    btn.addEventListener("click", function () { $("smWage").value = btn.getAttribute("data-quick-wage"); });
  });

  $("printSlipBtn").addEventListener("click", function () {
    if (state.slip && state.slip.available) window.print();
  });
  T.enableTapSelect($("slipCopyArea"));

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if ($("confirmOverlay").classList.contains("open")) closeConfirm(false);
    else if ($("staffOverlay").classList.contains("open")) closeStaffModal();
  });

  // ---------- 시작 ----------
  renderHeader();
  T.api("/api/owner/state?month=" + encodeURIComponent(state.month)).then(function (data) {
    state.data = data;
    showApp();
    renderManage();
    renderSub();
    if (state.sub === "slips") loadSlip(); else renderSlips();
  }).catch(function () {
    showLogin();
  });
})();
