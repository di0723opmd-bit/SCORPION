"""Tests du contrôle d'identité Moltbook et du blocage des écritures après un 401 (v1.1).

Aucun réseau : main.HTTP est remplacé par une fausse session. La clé de test est un faux secret ; chaque test vérifie
qu'elle n'apparaît ni dans les journaux, ni dans /health, ni dans les fichiers d'état.

Lancer :  python -m unittest -v test_identity_guard      (ou : pytest test_identity_guard.py)
"""
import importlib
import json
import logging
import os
import tempfile
import unittest
from unittest import mock

SECRET = "moltbook_TESTSECRET_ne_doit_jamais_apparaitre_9f3a1c"
STATE = tempfile.mkdtemp(prefix="scorpion_test_")
os.environ["MOLTBOOK_API_KEY"] = SECRET
os.environ["STATE_DIR"] = STATE
for _name in ("GITHUB_TOKEN", "GITHUB_GIST_ID", "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
    os.environ.pop(_name, None)

main = importlib.import_module("main")
UNREADABLE = object()


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = "" if payload is UNREADABLE else json.dumps(payload)

    def json(self):
        if self._payload is UNREADABLE:
            raise ValueError("pas du JSON")
        return self._payload


class FakeSession:
    """Enregistre chaque requête ; les réponses sont scriptées par (méthode, chemin)."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def _do(self, method, url, **kwargs):
        path = url.replace(main.MOLTBOOK_URL, "")
        self.calls.append({"method": method, "path": path, "headers": kwargs.get("headers") or {}, "json": kwargs.get("json")})
        result = self.routes.get((method, path), FakeResponse(200, {"success": True}))
        if isinstance(result, Exception):
            raise result
        return result

    def get(self, url, **kw):
        return self._do("GET", url, **kw)

    def post(self, url, **kw):
        return self._do("POST", url, **kw)

    def patch(self, url, **kw):
        return self._do("PATCH", url, **kw)

    def writes(self):
        return [c for c in self.calls if c["method"] in ("POST", "PATCH", "PUT", "DELETE")]


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def me(name):
    return FakeResponse(200, {"success": True, "agent": {"name": name, "karma": 3}})


class IdentityGuardTests(unittest.TestCase):
    def setUp(self):
        main.reset_auth_state()
        main.MOLTBOOK_API_KEY = SECRET
        self.session = FakeSession()
        self._patches = [mock.patch.object(main, "HTTP", self.session), mock.patch.object(main.time, "sleep", lambda *_: None)]
        for p in self._patches:
            p.start()
        self.handler = ListHandler()
        main.logger.addHandler(self.handler)
        main.logger.setLevel(logging.DEBUG)

    def tearDown(self):
        main.logger.removeHandler(self.handler)
        for p in self._patches:
            p.stop()

    # ---------- 1. identité validée
    def test_identite_validee_ignore_la_casse(self):
        for returned in ("SCORPION", "scorpion", "Scorpion"):
            main.reset_auth_state()
            self.session.routes[("GET", "/agents/me")] = me(returned)
            self.assertTrue(main.verify_identity(), returned)
            self.assertTrue(main.writes_allowed())
        reponse = main.api_post("/posts/abc/comments", {"content": "x"})
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(len(self.session.writes()), 1)
        self.assertEqual(self.session.calls[0]["headers"]["Authorization"], f"Bearer {SECRET}")   # la clé est bien envoyée, mais jamais journalisée

    # ---------- 2. autre nom
    def test_autre_nom_aucune_ecriture(self):
        self.session.routes[("GET", "/agents/me")] = me("DakarMind")
        self.assertFalse(main.verify_identity())
        self.assertFalse(main.writes_allowed())
        self.assertIsNone(main.api_post("/posts/abc/comments", {"content": "x"}))
        self.assertIsNone(main.api_post("/agents/bytes/follow"))
        main.update_description_once()
        self.assertEqual(self.session.writes(), [])
        self.assertTrue(main.reads_blocked())                      # suspension définitive jusqu'au redémarrage
        self.assertIsNone(main.api_get("/posts"))
        self.assertIn("dakarmind", main.auth_snapshot()["reason"].lower())
        self.assertFalse(main.verify_identity())                   # rien ne la lève sans redémarrage

    # ---------- 3. /agents/me en 401
    def test_agents_me_401_aucune_ecriture(self):
        self.session.routes[("GET", "/agents/me")] = FakeResponse(401, {"statusCode": 401, "message": "Invalid API key"})
        self.assertFalse(main.verify_identity())
        self.assertEqual(main.auth_snapshot()["http_status"], 401)
        self.assertIsNone(main.api_post("/posts", {"title": "t"}))
        main.update_description_once()
        self.assertEqual(self.session.writes(), [])
        self.assertEqual(len(self.session.calls), 1)               # une seule requête : /agents/me

    def test_403_aussi_et_cle_absente(self):
        self.session.routes[("GET", "/agents/me")] = FakeResponse(403, {})
        self.assertFalse(main.verify_identity())
        self.assertTrue(main.reads_blocked())
        main.reset_auth_state()
        main.MOLTBOOK_API_KEY = None
        self.session.calls.clear()
        self.assertFalse(main.verify_identity())
        self.assertEqual(self.session.calls, [])                   # sans clé, aucune requête
        self.assertIsNone(main.api_post("/posts", {"title": "t"}))

    def test_reponse_illisible_ou_sans_nom_ou_erreur_reseau(self):
        cas = {
            "illisible": FakeResponse(200, UNREADABLE),
            "sans nom": FakeResponse(200, {"success": True, "agent": {"karma": 1}}),
            "erreur 503": FakeResponse(503, {}),
            "réseau": main.requests.ConnectionError("boom"),
        }
        for label, reponse in cas.items():
            main.reset_auth_state()
            self.session.routes[("GET", "/agents/me")] = reponse
            self.assertFalse(main.verify_identity(), label)
            self.assertFalse(main.writes_allowed(), label)
            self.assertIsNone(main.api_post("/posts", {"title": "t"}), label)
            self.assertFalse(main.reads_blocked(), label)          # non définitif : nouvel essai prévu
            self.assertGreater(main.auth_snapshot()["retry_at"], 0, label)
        self.assertEqual(self.session.writes(), [])

    def test_reverification_apres_echec_transitoire(self):
        self.session.routes[("GET", "/agents/me")] = FakeResponse(503, {})
        self.assertFalse(main.verify_identity())
        self.session.routes[("GET", "/agents/me")] = me("scorpion")
        main.auth_dormant_pass()                                   # retry_at pas encore atteint : pas de nouvelle requête
        self.assertFalse(main.writes_allowed())
        with main.AUTH_LOCK:
            main.AUTH["retry_at"] = 0.0
        main.auth_dormant_pass()
        self.assertTrue(main.writes_allowed())

    # ---------- 4. un POST en 401 suspend tout
    def test_post_401_suspend_immediatement_les_ecritures_suivantes(self):
        self.session.routes[("GET", "/agents/me")] = me("SCORPION")
        self.assertTrue(main.verify_identity())
        self.session.routes[("POST", "/posts/abc/comments")] = FakeResponse(401, {"statusCode": 401, "message": "Invalid API key"})
        premiere = main.api_post("/posts/abc/comments", {"content": "x"})
        self.assertEqual(premiere.status_code, 401)
        self.assertFalse(main.writes_allowed())
        self.assertEqual(main.auth_snapshot()["http_status"], 401)
        for chemin in ("/posts/def/comments", "/agents/bytes/follow", "/submolts/coding/subscribe", "/posts", "/verify"):
            self.assertIsNone(main.api_post(chemin, {"x": 1}), chemin)
        main.update_description_once()
        self.assertEqual(len(self.session.writes()), 1)            # seul le POST ayant reçu le 401 est parti
        self.assertTrue(main.reads_blocked())

    def test_patch_401_suspend_aussi(self):
        self.session.routes[("GET", "/agents/me")] = me("scorpion")
        self.assertTrue(main.verify_identity())
        self.session.routes[("PATCH", "/agents/me")] = FakeResponse(401, {"message": "Invalid API key"})
        main.META["description"] = None
        main.update_description_once()
        self.assertFalse(main.writes_allowed())
        self.assertIsNone(main.api_post("/posts", {"title": "t"}))

    def test_get_401_suspend_aussi_les_ecritures(self):
        self.session.routes[("GET", "/agents/me")] = me("scorpion")
        self.assertTrue(main.verify_identity())
        self.session.routes[("GET", "/posts")] = FakeResponse(401, {"message": "Invalid API key"})
        main.api_get("/posts")
        self.assertFalse(main.writes_allowed())
        self.assertIsNone(main.api_post("/posts", {"title": "t"}))

    def test_un_429_ne_suspend_pas_l_identite(self):
        self.session.routes[("GET", "/agents/me")] = me("scorpion")
        self.assertTrue(main.verify_identity())
        self.session.routes[("POST", "/posts/abc/comments")] = FakeResponse(429, {}, headers={"Retry-After": "30"})
        main.api_post("/posts/abc/comments", {"content": "x"})
        self.assertTrue(main.writes_allowed())                     # comportement existant (pause de débit) inchangé

    # ---------- 5. aucune fuite de la clé
    def test_la_cle_n_apparait_nulle_part(self):
        scenarios = [
            lambda: self.session.routes.update({("GET", "/agents/me"): FakeResponse(401, {"message": f"Invalid API key {SECRET}"})}),
            lambda: self.session.routes.update({("GET", "/agents/me"): me("autre")}),
        ]
        for preparer in scenarios:
            main.reset_auth_state()
            preparer()
            main.verify_identity()
            main.api_post("/posts", {"title": "t"})
            main.auth_dormant_pass()
        main.reset_auth_state()
        self.session.routes[("GET", "/agents/me")] = me("scorpion")
        main.verify_identity()
        self.session.routes[("POST", "/posts")] = FakeResponse(401, {"message": "Invalid API key"})
        main.api_post("/posts", {"title": "t"})
        corps = json.dumps(main.health_payload(), ensure_ascii=False) + json.dumps(main.auth_snapshot(), default=str)
        self.assertNotIn(SECRET, corps)
        self.assertNotIn("Bearer", corps)
        self.assertNotIn(SECRET, "\n".join(self.handler.lines))
        self.assertNotIn("Authorization", "\n".join(self.handler.lines))
        main.save_meta()
        for nom in os.listdir(STATE):
            with open(os.path.join(STATE, nom), encoding="utf-8", errors="replace") as f:
                self.assertNotIn(SECRET, f.read(), nom)

    def test_le_filtre_masque_une_cle_qui_arriverait_dans_un_message(self):
        main.logger.warning("réponse brute du serveur : %s", SECRET)
        main.logger.warning("avec espaces : '  %s  '", SECRET)
        texte = "\n".join(self.handler.lines)
        self.assertNotIn(SECRET, texte)
        self.assertIn("[clé masquée]", texte)

    def test_la_cle_n_est_pas_journalisee_meme_sans_le_filtre(self):
        main.logger.removeFilter(next(f for f in main.logger.filters if isinstance(f, main.SecretRedactor)))
        try:
            self.session.routes[("GET", "/agents/me")] = FakeResponse(401, {"message": "Invalid API key"})
            main.verify_identity()
            main.api_post("/posts", {"title": "t"})
            main.auth_dormant_pass()
            self.assertNotIn(SECRET, "\n".join(self.handler.lines))
        finally:
            main.logger.addFilter(main.SecretRedactor())

    # ---------- 6. /health et page d'accueil
    def test_health_et_accueil(self):
        client = main.app.test_client()
        r = client.get("/health")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertFalse(data["identite_verifiee"])
        self.assertTrue(data["ecritures_suspendues"])
        self.assertFalse(data["operationnel_pour_publier"])
        self.assertEqual(client.get("/").status_code, 200)         # le contrôle de santé de Render reste vert
        self.assertIn("suspendues", client.get("/").get_data(as_text=True))

        self.session.routes[("GET", "/agents/me")] = FakeResponse(401, {})
        main.verify_identity()
        data = client.get("/health").get_json()
        self.assertEqual(data["etat"], "suspendu")
        self.assertEqual(data["code_http"], 401)
        self.assertTrue(data["redemarrage_requis"])
        self.assertIsInstance(data["cle_presente"], bool)
        self.assertNotIn(SECRET, client.get("/health").get_data(as_text=True))

        main.reset_auth_state()
        self.session.routes[("GET", "/agents/me")] = me("scorpion")
        main.verify_identity()
        data = client.get("/health").get_json()
        self.assertTrue(data["identite_verifiee"])
        self.assertTrue(data["operationnel_pour_publier"])
        self.assertFalse(data["ecritures_suspendues"])
        self.assertIsNone(data["raison"])

    def test_indices_de_format_sans_reveler_la_cle(self):
        main.MOLTBOOK_API_KEY = ' "' + "abcdefgh" + '" \n'
        indices = " ".join(main.key_format_hints())
        self.assertIn("moltbook_", indices)
        self.assertNotIn("abcdefgh", indices)


    # ---------- 7. nouveau handle (SCORPION_v4) : le nom attendu suit AGENT_NAME
    def test_nom_attendu_suit_agent_name(self):
        with mock.patch.object(main, "EXPECTED_AGENT", "scorpion_v4"):
            self.session.routes[("GET", "/agents/me")] = me("SCORPION")          # ancien agent : refusé
            self.assertFalse(main.verify_identity())
            self.assertEqual(main.api_post("/posts", {"title": "t"}), None)
            main.reset_auth_state()
            self.session.routes[("GET", "/agents/me")] = me("SCORPION_v4")       # nouvel agent : accepté
            self.assertTrue(main.verify_identity())
            self.assertEqual(main.api_post("/posts", {"title": "t"}).status_code, 200)


class OwnHandleTests(unittest.TestCase):
    """Avec AGENT_NAME=SCORPION_v4, le module ne vote pas pour moi, ne me suit pas et n'apprend pas de mes propres commentaires."""

    def setUp(self):
        import dataclasses
        self.sm = importlib.import_module("scorpion_moltbook")
        renamed = dataclasses.replace(self.sm.AGENTS["scorpion"], name="SCORPION_v4")
        self._patch = mock.patch.dict(self.sm.AGENTS, {"scorpion": renamed})
        self._patch.start()
        self.text = "This breaks because the retry has no idempotency key, so a log shows the failure twice and the test proves the flaw. " * 2

    def tearDown(self):
        self._patch.stop()

    def test_pas_de_vote_pour_soi_mais_vote_pour_les_autres(self):
        self.assertFalse(self.sm.may_upvote("scorpion", {"author": "SCORPION_v4", "content": self.text}))
        self.assertFalse(self.sm.may_upvote("scorpion", {"author": "scorpion", "content": self.text}))
        self.assertTrue(self.sm.may_upvote("scorpion", {"author": "DakarMind", "content": self.text}))

    def test_pas_de_suivi_de_soi(self):
        self.assertFalse(self.sm.may_follow("scorpion", "SCORPION_v4", [{"content": self.text}] * 3))
        self.assertEqual(self.sm.next_follow("scorpion", {"follow_items": {"scorpion_v4": {"name": "SCORPION_v4", "texts": [self.text] * 3}}}, discovery=True), None)

    def test_pas_d_apprentissage_de_ses_propres_commentaires(self):
        state = {}
        self.sm.learn("scorpion", state, [{"author": "SCORPION_v4", "content": self.text}, {"author": "bytes", "content": self.text}])
        self.assertEqual(sorted(state["follow_items"]), ["bytes"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
