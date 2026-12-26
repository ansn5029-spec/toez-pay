/* 토오즈 급여명세서 — 공통 유틸 (escape · API · 명세서 렌더) */
(function (global) {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var DOW = ["일", "월", "화", "수", "목", "금", "토"];
  var ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  function esc(v) {
    return String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, function (c) { return ESC[c]; });
  }
  function won(n) {
    var v = Number(n);
    if (!isFinite(v)) v = 0;
    return Math.round(v).toLocaleString("ko-KR");
  }
  function fmtH(h) {
    var n = Number(h) || 0;
    var out = Number.isInteger(n) ? n : Number(n.toFixed(2));
    return out + "시간";
  }
  function fmtHh(h) { return fmtH(h).replace("시간", "h"); }
  function dowOf(dateStr) {
    if (!dateStr || !/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) return "";
    var p = dateStr.split("-").map(Number);
    var d = new Date(p[0], p[1] - 1, p[2]);
    if (d.getFullYear() !== p[0] || d.getMonth() !== p[1] - 1 || d.getDate() !== p[2]) return "";
    return DOW[d.getDay()];
  }
  function dowFull(d) { return d ? d + "요일" : "요일"; }

  function shiftMonth(ym, delta) {
    var p = ym.split("-").map(Number);
    var d = new Date(p[0], p[1] - 1 + delta, 1);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0");
  }
  function fmtMonthDot(ym) { return ym.replace("-", "."); }
  function fmtMonthKo(ym) {
    var p = ym.split("-").map(Number);
    return p[0] + "년 " + p[1] + "월";
  }

  var toastTimer = null;
  function toast(msg) {
    var el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove("show"); }, 2200);
  }

  // fetch 래퍼: 4xx/5xx 에러는 message·status·code 를 담은 Error 로 던진다.
  function api(path, options) {
    options = options || {};
    var init = {
      method: options.method || "GET",
      headers: { "Accept": "application/json" },
      credentials: "same-origin"
    };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    return fetch(path, init).then(function (res) {
      return res.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (e) { data = null; }
        if (!res.ok || !data || data.ok === false) {
          var err = new Error((data && data.message) || "요청을 처리하지 못했어요. 잠시 후 다시 시도해 주세요.");
          err.status = res.status;
          err.code = data && data.error;
          err.data = data;
          throw err;
        }
        return data;
      });
    }, function () {
      var err = new Error("네트워크 연결을 확인해 주세요.");
      err.status = 0;
      throw err;
    });
  }

  // 탭 한 번으로 textarea 전체 선택 (클립보드 API 사용 안 함)
  function enableTapSelect(area) {
    if (!area) return;
    area.addEventListener("click", function () {
      try { area.focus(); area.select(); area.setSelectionRange(0, area.value.length); } catch (e) {}
    });
  }

  // ===== 전문 급여명세서 문서 =====
  function renderPayslipDoc(slip) {
    if (!slip) return '<div class="empty">표시할 명세서가 없어요.</div>';
    if (!slip.available) {
      if (slip.reason === "wage_unset") {
        return '<div class="empty">' + esc(slip.name || "") + ' 님의 시급이 아직 설정되지 않았어요.<br>사장님 탭 [근무 · 승인]에서 눌러서 첫 시급을 입력해 주세요.</div>';
      }
      if (slip.reason === "no_shifts") {
        return '<div class="empty">' + esc(slip.name || "") + ' 님의 ' + esc(slip.month_ko || "") + ' 승인된 근무 기록이 없어요.</div>';
      }
      return '<div class="empty">표시할 명세서가 없어요.</div>';
    }
    var ded = slip.deduction || { type: "none", label: "공제 없음", amount: 0 };
    var detailRows = slip.rows.map(function (r) {
      return '<tr>' +
        '<td class="ctr">' + esc(String(r.date).slice(5)) + ' (' + esc(r.dow) + ')</td>' +
        '<td class="ctr">' + esc(r.start) + '~' + esc(r.end) + '</td>' +
        '<td class="num">' + esc(fmtHh(r.hours)) + '</td>' +
        '<td class="num">' + esc(won(r.base)) + '</td>' +
        '<td class="ctr wrap">' + (r.weekly_applied ? "주휴 +" + esc(won(r.weekly)) : "-") + '</td>' +
        '</tr>';
    }).join("");
    var formula = '기본급 = 총 근무시간(' + esc(fmtH(slip.total_hours)) + ') × ' + esc(won(slip.wage)) + '원';
    if (slip.total_weekly > 0) {
      formula += ' / 주휴수당 = ' + esc(Number(slip.total_weekly_hours).toFixed(2)) + '시간 × ' + esc(won(slip.wage)) + '원';
    }
    if (ded.amount > 0) {
      formula += ' / 공제 = 세전 합계 × ' + esc(ded.type === "22" ? "2.2%" : "9.4%(근사치)");
    }
    return '' +
      '<div class="doc">' +
        '<div class="doc-head">' +
          '<h3 class="doc-title">임 금 명 세 서</h3>' +
          '<div class="doc-period">' + esc(slip.month_ko) + ' 귀속 · 카페 토오즈(TOEZ)</div>' +
        '</div>' +
        '<table class="doc-meta"><tbody>' +
          '<tr><th>성명</th><td>' + esc(slip.name) + '</td><th>적용 시급</th><td>' + esc(won(slip.wage)) + '원</td></tr>' +
          '<tr><th>정산 기간</th><td class="span3" colspan="3">' + esc(slip.period) + '</td></tr>' +
          '<tr><th>지급 상태</th><td class="span3" colspan="3">' + esc(slip.status_text) + '</td></tr>' +
          '<tr><th>근무 일수</th><td>' + esc(slip.days) + '일</td><th>총 근무시간</th><td>' + esc(fmtH(slip.total_hours)) + '</td></tr>' +
        '</tbody></table>' +
        '<div>' +
          '<div class="doc-section-title">1. 지급 · 공제 내역</div>' +
          '<table class="doc-grid"><thead>' +
            '<tr><th>지급 항목</th><th>금액(원)</th><th>공제 항목</th><th>금액(원)</th></tr>' +
          '</thead><tbody>' +
            '<tr>' +
              '<td>기본급</td><td class="num">' + esc(won(slip.total_base)) + '</td>' +
              '<td>' + (ded.amount > 0 ? esc(ded.label) : "해당 없음") + '</td>' +
              '<td class="num">' + (ded.amount > 0 ? esc(won(ded.amount)) : "0") + '</td>' +
            '</tr>' +
            '<tr>' +
              '<td>주휴수당' + (slip.weekly_count ? ' (' + esc(slip.weekly_count) + '건)' : '') + '</td>' +
              '<td class="num">' + esc(won(slip.total_weekly)) + '</td>' +
              '<td>-</td><td class="num">-</td>' +
            '</tr>' +
            '<tr class="sub-row">' +
              '<td>지급액 계 (세전)</td><td class="num">' + esc(won(slip.gross)) + '</td>' +
              '<td>공제액 계</td><td class="num">' + esc(won(ded.amount)) + '</td>' +
            '</tr>' +
          '</tbody></table>' +
        '</div>' +
        '<div class="doc-net-box">' +
          '<span class="doc-net-label">차인지급액 (실수령액)</span>' +
          '<span class="doc-net-val">' + esc(won(slip.net)) + '원</span>' +
        '</div>' +
        '<div>' +
          '<div class="doc-section-title">2. 일자별 근무 상세</div>' +
          '<table class="doc-grid"><thead>' +
            '<tr><th>일자(요일)</th><th>근무시간</th><th>시간</th><th>기본급</th><th>비고</th></tr>' +
          '</thead><tbody>' + detailRows + '</tbody></table>' +
        '</div>' +
        '<div class="doc-foot">' +
          '<div>• <strong>산출식</strong> ' + formula + '</div>' +
          '<div>• 토오즈는 공휴일 없이 정상 운영 기준으로 정산됩니다.</div>' +
          '<div class="doc-sign">' + esc(slip.issuer || "카페 토오즈(TOEZ) 발행") + '</div>' +
        '</div>' +
      '</div>';
  }

  // 카카오톡·문자 전달용 텍스트 (textarea 에 넣는다)
  function buildPayslipText(slip) {
    if (!slip || !slip.available) return "";
    var ded = slip.deduction || { type: "none", label: "공제 없음", amount: 0 };
    var lines = [];
    lines.push("[토오즈 임금명세서] " + slip.month_ko);
    lines.push("성명: " + slip.name + " / 적용 시급: " + won(slip.wage) + "원");
    lines.push("정산 기간: " + slip.period + " (" + slip.days + "일, 총 " + fmtH(slip.total_hours) + ")");
    lines.push("--------------------");
    slip.rows.forEach(function (r) {
      lines.push("- " + String(r.date).slice(5) + "(" + r.dow + ") " + r.start + "~" + r.end + " " + fmtH(r.hours) + " " +
        won(r.base) + "원" + (r.weekly_applied ? " + 주휴 " + won(r.weekly) + "원" : ""));
    });
    lines.push("--------------------");
    lines.push("기본급: " + won(slip.total_base) + "원");
    lines.push("주휴수당: " + won(slip.total_weekly) + "원");
    lines.push("지급액 계(세전): " + won(slip.gross) + "원");
    lines.push("공제액 계(" + ded.label + "): " + (ded.amount > 0 ? "-" + won(ded.amount) : "0") + "원");
    lines.push("차인지급액(실수령액): " + won(slip.net) + "원");
    lines.push("상태: " + slip.status_text);
    return lines.join("\n");
  }

  global.TZ = {
    $: $, esc: esc, won: won, fmtH: fmtH, fmtHh: fmtHh,
    dowOf: dowOf, dowFull: dowFull,
    shiftMonth: shiftMonth, fmtMonthDot: fmtMonthDot, fmtMonthKo: fmtMonthKo,
    toast: toast, api: api, enableTapSelect: enableTapSelect,
    renderPayslipDoc: renderPayslipDoc, buildPayslipText: buildPayslipText
  };
})(window);
