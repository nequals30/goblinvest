"""/dashboard and /dashboards/{slug}: view and edit a dashboard's YAML.

The Main Dashboard is the built-in nav entry; the others are the user's own
`kind='dashboard'` nav rows. Both are a file under the user's `dashboards/`
folder, named by the nav slug, and render the same way.
"""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse

from goblinvest import dashboards, storage, vaults
from goblinvest.auth import Conn, CurrentUser
from goblinvest.nav import Nav, find_dashboard
from goblinvest.templates import page

router = APIRouter()

MAIN_TITLE = "Main Dashboard"


def _user_dashboard(conn, user_id: int, slug: str) -> str:
    """The label of one of the user's own dashboards, or a 404."""
    item = find_dashboard(conn, user_id, slug)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such dashboard.")
    return item.label


def _view(request: Request, user, nav, slug: str, label: str, url: str):
    parsed = dashboards.parse(dashboards.read(user.id, slug, label))
    title = parsed.title or label
    context = {"title": title, "edit_url": f"{url}/edit", "errors": [], "cards": []}
    if parsed.error:
        context["errors"] = [parsed.error]
        return page(request, "dashboard.html", user, nav, **context)
    # A bad card shows its error where it would have been drawn; a bad table
    # breaks whichever cards read it, so it is said once, at the top.
    context["errors"] = [e for e in parsed.errors if e.startswith("table ")]
    try:
        with vaults.open_vault(user.id) as vault:
            context["cards"] = dashboards.render(vault, parsed)
    except vaults.VaultMissing:
        context["no_vault"] = True
    return page(request, "dashboard.html", user, nav, **context)


def _editor(request: Request, user, nav, slug: str, label: str, url: str, text: str, errors=()):
    return page(
        request,
        "dashboard_edit.html",
        user,
        nav,
        status_code=status.HTTP_400_BAD_REQUEST if errors else status.HTTP_200_OK,
        title=label,
        text=text,
        errors=list(errors),
        filename=storage.dashboard_path(user.id, slug).name,
        edit_url=f"{url}/edit",
        view_url=url,
    )


def _save(request: Request, user, nav, slug: str, label: str, url: str, text: str):
    parsed = dashboards.parse(text)
    if not parsed.ok:
        return _editor(request, user, nav, slug, label, url, text, parsed.errors)
    dashboards.write(user.id, slug, text)
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/dashboard")
def main_dashboard(request: Request, user: CurrentUser, nav: Nav):
    return _view(request, user, nav, dashboards.MAIN_SLUG, MAIN_TITLE, "/dashboard")


@router.get("/dashboard/edit")
def edit_main_dashboard(request: Request, user: CurrentUser, nav: Nav):
    text = dashboards.read(user.id, dashboards.MAIN_SLUG, MAIN_TITLE)
    return _editor(request, user, nav, dashboards.MAIN_SLUG, MAIN_TITLE, "/dashboard", text)


@router.post("/dashboard/edit")
def save_main_dashboard(
    request: Request, user: CurrentUser, nav: Nav, text: Annotated[str, Form()] = ""
):
    return _save(request, user, nav, dashboards.MAIN_SLUG, MAIN_TITLE, "/dashboard", text)


@router.get("/dashboards/{slug}")
def user_dashboard(request: Request, conn: Conn, user: CurrentUser, nav: Nav, slug: str):
    label = _user_dashboard(conn, user.id, slug)
    return _view(request, user, nav, slug, label, f"/dashboards/{slug}")


@router.get("/dashboards/{slug}/edit")
def edit_user_dashboard(request: Request, conn: Conn, user: CurrentUser, nav: Nav, slug: str):
    label = _user_dashboard(conn, user.id, slug)
    text = dashboards.read(user.id, slug, label)
    return _editor(request, user, nav, slug, label, f"/dashboards/{slug}", text)


@router.post("/dashboards/{slug}/edit")
def save_user_dashboard(
    request: Request,
    conn: Conn,
    user: CurrentUser,
    nav: Nav,
    slug: str,
    text: Annotated[str, Form()] = "",
):
    label = _user_dashboard(conn, user.id, slug)
    return _save(request, user, nav, slug, label, f"/dashboards/{slug}", text)
