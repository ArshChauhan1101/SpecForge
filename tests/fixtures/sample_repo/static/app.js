document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("login-form");
  form.addEventListener("submit", () => {
    form.querySelector("button").disabled = true;
  });
});
