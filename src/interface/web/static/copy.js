// 글 화면 '복사' 버튼(#20) — data-copy가 가리키는 읽기 전용 글상자의 프롬프트를 클립보드에 넣는다.
// 대시보드 CSP는 이 파일(같은 출처)만 허용한다. 인라인 스크립트는 쓰지 않는다.
(function () {
  "use strict";

  function fallbackCopy(field) {
    field.focus();
    field.select();
    try {
      return document.execCommand("copy");
    } catch (e) {
      return false;
    }
  }

  function show(button, text) {
    var original = button.getAttribute("data-label") || button.textContent;
    button.setAttribute("data-label", original);
    button.textContent = text;
    window.setTimeout(function () { button.textContent = original; }, 2000);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("button[data-copy]") : null;
    if (!button) {
      return;
    }
    var field = document.getElementById(button.getAttribute("data-copy"));
    if (!field) {
      return;
    }
    var text = field.value;
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(
        function () { show(button, "복사됨"); },
        function () { show(button, fallbackCopy(field) ? "복사됨" : "길게 눌러 복사"); }
      );
      return;
    }
    show(button, fallbackCopy(field) ? "복사됨" : "길게 눌러 복사");
  });
})();
