from fastapi import APIRouter

from app.api.action import router as action_router
from app.api.response_helpers import JSONResponse
from app.api.agencies import router as agencies_router
from app.api.admin import router as admin_router
from app.api.bills import router as bills_router
from app.api.cards import router as cards_router
from app.api.compare import router as compare_router
from app.api.congress import router as congress_router
from app.api.court import router as court_router
from app.api.disclosure_scans import router as disclosure_scans_router
from app.api.district_shapes import router as district_shapes_router
from app.api.election_archive import router as election_archive_router
from app.api.election_map import router as election_map_router
from app.api.elections import router as elections_router
from app.api.explore import router as explore_router
from app.api.feed import router as feed_router
from app.api.feedback import router as feedback_router
from app.api.health import router as health_router
from app.api.justices import router as justices_router
from app.api.leaderboard import router as leaderboard_router
from app.api.nominations import router as nominations_router
from app.api.notable import router as notable_router
from app.api.pipeline import router as pipeline_router
from app.api.photos import router as photos_router
from app.api.politicians import router as politicians_router
from app.api.presidents import router as presidents_router
from app.api.presidential_support import router as presidential_support_router
from app.api.public import router as public_router
from app.api.redistricting import router as redistricting_router
from app.api.representatives import router as representatives_router
from app.api.search import router as search_router
from app.api.sections import router as sections_router
from app.api.senators import router as senators_router
from app.api.sitemap import router as sitemap_router
from app.api.special_elections import router as special_elections_router
from app.api.sources import router as sources_router
from app.api.crawler import router as crawler_router
from app.api.this_week import router as this_week_router
from app.api.visits import router as visits_router
from app.api.year_review import router as year_review_router

api_router = APIRouter(prefix="/api", default_response_class=JSONResponse)

api_router.include_router(health_router, tags=["health"])
api_router.include_router(politicians_router, tags=["politicians"])
api_router.include_router(photos_router, tags=["photos"])
api_router.include_router(disclosure_scans_router, tags=["photos"])
api_router.include_router(senators_router, tags=["senators"])
api_router.include_router(representatives_router, tags=["representatives"])
api_router.include_router(presidents_router, tags=["presidents"])
api_router.include_router(presidential_support_router, tags=["presidential-support"])
api_router.include_router(justices_router, tags=["justices"])
api_router.include_router(court_router, tags=["justices"])
api_router.include_router(leaderboard_router, tags=["leaderboard"])
api_router.include_router(explore_router, tags=["explore"])
api_router.include_router(agencies_router, tags=["agencies"])
api_router.include_router(action_router, tags=["action"])
api_router.include_router(election_map_router, tags=["elections"])
api_router.include_router(election_archive_router, tags=["elections"])
api_router.include_router(year_review_router, tags=["congress"])
api_router.include_router(elections_router, tags=["elections"])
api_router.include_router(redistricting_router, tags=["elections"])
api_router.include_router(district_shapes_router, tags=["elections"])
api_router.include_router(special_elections_router, tags=["elections"])
api_router.include_router(bills_router, tags=["bills"])
api_router.include_router(congress_router, tags=["congress"])
api_router.include_router(nominations_router, tags=["nominations"])
api_router.include_router(cards_router, tags=["cards"])
api_router.include_router(compare_router, tags=["compare"])
api_router.include_router(this_week_router, tags=["this-week"])
api_router.include_router(sections_router, tags=["sections"])
api_router.include_router(search_router, tags=["search"])
api_router.include_router(sources_router, tags=["sources"])
api_router.include_router(crawler_router, tags=["sources"])
api_router.include_router(notable_router, tags=["notable"])
api_router.include_router(feedback_router, tags=["feedback"])
api_router.include_router(pipeline_router, tags=["pipeline"])
api_router.include_router(admin_router, tags=["admin"])
api_router.include_router(public_router, prefix="/public/v1", tags=["public"])
api_router.include_router(visits_router, tags=["visits"])
api_router.include_router(sitemap_router, tags=["sitemap"])
api_router.include_router(feed_router, tags=["feed"])
