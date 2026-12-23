// Live character counter for the description field. Progressive enhancement
// only — the maxlength attribute and the server enforce the real limit.
(function () {
  "use strict";
  var area = document.querySelector("textarea[data-counter]");
  if (!area) return;
  var out = document.getElementById(area.dataset.counter);
  if (!out) return;
  var max = parseInt(area.getAttribute("maxlength"), 10);
  var update = function () {
    out.textContent = "(" + area.value.length + " / " + max + ")";
  };
  area.addEventListener("input", update);
  update();
})();

// Slice count is required for the per-slice cake types (birthday/kids/wedding/
// shaped) and optional for Desszertek/Egyéb. Keep the `required` attribute and
// the */"nem kötelező" markers in sync with the chosen type. Progressive
// enhancement only — orders.validate() enforces the rule server-side.
(function () {
  "use strict";
  var portions = document.getElementById("portions");
  var type = document.getElementById("cake_type");
  if (!portions || !type) return;
  var required = (portions.dataset.portionsRequiredTypes || "").split(",").filter(Boolean);
  var star = document.querySelector("[data-portions-req]");
  var opt = document.querySelector("[data-portions-opt]");
  var sync = function () {
    var need = required.indexOf(type.value) !== -1;
    portions.required = need;
    if (star) star.hidden = !need;
    if (opt) opt.hidden = need;
  };
  type.addEventListener("change", sync);
  sync();
})();

// Ignore the second click of a double-click on the submit button: it would send
// a second verification e-mail and invalidate the link in the first one.
// Progressive enhancement only — the server copes with a double submit too.
(function () {
  "use strict";
  var form = document.querySelector(".co-form-card form");
  if (!form) return;
  var last = -Infinity;
  form.addEventListener("submit", function (event) {
    if (event.timeStamp - last < 3000) {
      event.preventDefault();
      return;
    }
    last = event.timeStamp;
  });
})();

// Back button: the browser may restore the page exactly as it was left, including
// a Turnstile token that is already used up, and the next submit would be refused.
// Ask for a fresh one. (Sending the page as "no-store" would avoid this without JS,
// but the visitor would lose everything typed into the form.)
window.addEventListener("pageshow", function (event) {
  if (event.persisted && window.turnstile) window.turnstile.reset();
});
