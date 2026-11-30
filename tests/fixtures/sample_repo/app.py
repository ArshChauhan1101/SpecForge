"""Tiny Flask app used as SpecForge's sample target repository."""
from flask import Flask, redirect, render_template, request, session

from models import find_user, init_db

app = Flask(__name__)
app.secret_key = "dev-only-change-me"  # intentionally hard-coded: SpecForge should flag this


@app.route("/")
def index():
    if "user_id" not in session:
        return redirect("/login")
    return render_template("login.html", message="Welcome back!")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = find_user(request.form["email"], request.form["password"])
        if user:
            session["user_id"] = user["id"]
            return redirect("/")
        return render_template("login.html", message="Invalid credentials"), 401
    return render_template("login.html", message=None)


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
