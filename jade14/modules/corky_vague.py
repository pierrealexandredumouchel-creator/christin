# -*- coding: utf-8 -*-
"""
Garde anti-botnet de corky pour Millie (#montreal, #kodi).

Ce que montrent les logs de Millie (octobre-novembre 2026) :
  - #montreal cache les joins jusqu'au +v de Moderateur, qui voice par paquets.
    Des joins « dans la même seconde » sont donc normaux : ce n'est PAS un signe.
  - Chaque clone a le même profil : nick = prénom anglais (Giuseppe, Kraig),
    ident = 2 à 6 lettres au hasard (wshuv, kzp, ~pgvkj), host = IP brute ou
    hébergeur (linode, tzulo, oracle...), et il n'a jamais parlé avant.
  - 3 à 20 s après le +v, il colle une ligne fixe : le message « BOTNET /
    vampire » ou la fausse accusation contre Simon (« ici Simon Mathieu ... »).

Ce que fait la garde :
  1. QUARANTAINE : quand quelqu'un reçoit +v alors qu'il a le profil de clone
     et qu'il est inconnu, Millie lui enlève la voix tout de suite (-v).
     Le canal est modéré : sans voix, la ligne haineuse ne passe pas.
  2. SIGNATURE   : ligne BOTNET/vampire, ou fausse accusation contre Simon,
     ou même ligne collée par 2 nicks inconnus en 15 s -> ban *!*@host + kick.
  3. PREUVES     : chaque événement est écrit en UTC avec la ligne brute du
     serveur (nick!ident@host complet) dans logs/corky/preuves/.
Les bans sont retirés après BAN_DUREE s (la liste de bans est limitée).
Les maîtres, les bots de confiance et les gens déjà connus ne sont jamais touchés.

Le module ne touche pas au socket : ligne() renvoie les commandes IRC à
envoyer, Millie les envoie.
"""
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timezone

BAN_DUREE = 3600                # bans retirés après 1 h
ECHO_T, ECHO_MIN = 15, 20       # même ligne par 2 nicks inconnus en 15 s
INCIDENT_PAUSE = 300            # 5 min sans activité -> nouvel incident
SUSPECT_VIE = 3600              # on suit un suspect 1 h après son join
LIMITE_DUREE = 1800             # +l retiré 30 min après la dernière activité du botnet

_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_HEBERGEUR = re.compile(
    r"linodeusercontent|amazonaws|googleusercontent|vultr|contabo|hetzner|"
    r"tzulo|ovh|\.ip-\d+-\d+-\d+\.|your-server|digitalocean|leaseweb|"
    r"choopa|m247|datacamp|cdn77|hostwinds|colocrossing|oraclecloud", re.I)
_FAI_LOCAL = re.compile(
    r"videotron|bell\.ca|sympatico|virginmobile|rogers|cogeco|fizz|telus|"
    r"ebox|distributel|sogetel|derytele|teksavvy|users\.undernet\.org|irccloud", re.I)
_IDENTS_CLIENTS = {"kvirc", "pirch", "mirc", "hexchat", "irssi", "weechat", "guest",
                   "user", "moi", "web", "webchat", "textual", "quassel", "androirc"}

_BOTNET = re.compile(r"botnet all around|im\+?vampire|je vous d[ée]membre", re.I)
_MOTS = re.compile(r"botnet|vampire|tuer|d[ée]membr", re.I)
_SIMON = re.compile(r"simon\W*mathieu", re.I)
_SIMON_DIFF = re.compile(r"p[èe]re pervers|father of 3|p[ée]do|escort|handjob|enfants", re.I)


def _gothiques(txt):
    """Nombre de caractères 'Mathematical Alphanumeric Symbols' (𝖛𝖆𝖒𝖕…)."""
    return sum(1 for c in txt if 0x1D400 <= ord(c) <= 0x1D7FF)


def _norme(txt):
    t = unicodedata.normalize("NFKC", txt).casefold()
    return re.sub(r"\s+", " ", t).strip()


def _decoupe(hostmask):
    nick, _, reste = hostmask.partition("!")
    ident, _, host = reste.partition("@")
    return nick, ident, host


def masque_ban(hostmask):
    return "*!*@" + hostmask.rsplit("@", 1)[-1]


def profil_clone(nick, ident, host):
    """Profil des clones de corky : prénom anglais + ident au hasard + IP brute/hébergeur."""
    i = ident.lstrip("~").casefold()
    if not re.match(r"^[A-Z][a-z]{2,10}$", nick):
        return False
    if not re.match(r"^[a-z]{2,6}$", i) or i in _IDENTS_CLIENTS:
        return False
    n = nick.casefold()
    if n.startswith(i[:3]) or i.startswith(n[:3]):
        return False      # ident tiré du nick : une vraie personne
    if _FAI_LOCAL.search(host):
        return False
    return bool(_IPV4.match(host) or ":" in host or _HEBERGEUR.search(host))


def signature(msg):
    """Raison si la ligne est une ligne connue du botnet, sinon None."""
    n = _norme(msg)
    if _BOTNET.search(n) or (_gothiques(msg) >= 5 and _MOTS.search(n)):
        return "message BOTNET/vampire"
    if _SIMON.search(n) and _SIMON_DIFF.search(n):
        return "fausse accusation contre Simon"
    return None


class Garde:
    def __init__(self, canaux, fiable, dossier, connus_fichier=None,
                 actif=True, envoyer=True, moi="Millie", maitre=None, alerte_a=None,
                 canaux_action=None, limites=None):
        """
        canaux  : canaux surveillés, ex. {"#montreal", "#kodi"}
        fiable  : fonction (nick, hostmask) -> True pour maîtres / bots de confiance
        dossier : où écrire les preuves
        canaux_action : canaux où le bot peut agir (les autres : preuves seulement).
                        None = automatique : là où le bot a le @ (suivi des MODE +o/-o et NAMES)
        limites : {canal: n} -> pendant une vague, le canal passe en +l n (ex. {"#kodi": 12})
        connus_fichier : json des gens déjà connus (nick|ident), gardé entre redémarrages
        envoyer : False = mode à blanc (on note, on ne renvoie aucune commande)
        """
        self.canaux = {c.casefold() for c in canaux}
        self.canaux_action = None if canaux_action is None else {c.casefold() for c in canaux_action}
        self.op = set()        # canaux où le bot a le @ (mode automatique)
        self.limites = {c.casefold(): n for c, n in (limites or {}).items()}
        self.limite_fin = {}   # canal cf -> (t_fin, nom du canal)
        self.fiable = fiable
        self.maitre = maitre or fiable   # un maître qui donne +v rend la personne « connue »
        self.alerte_a = alerte_a         # nick à prévenir en privé à chaque nouvel incident
        self._alertes = []
        self.dossier = dossier
        self.actif = actif
        self.envoyer = envoyer
        self.moi = moi.casefold()
        self.nom = moi
        self.connus_fichier = connus_fichier
        self.connus = set()
        if connus_fichier and os.path.exists(connus_fichier):
            try:
                with open(connus_fichier, encoding="utf-8") as f:
                    self.connus = set(json.load(f))
            except Exception:
                self.connus = set()
        self._connus_sale = 0
        self.profils = {}      # nick cf -> (t, hostmask, clone?)
        self.suspects = {}     # nick cf -> t
        self.dits = {}         # canal -> [(t, texte normé, nick, hostmask, brut, texte)]
        self.punis = {}        # (canal, nick cf) -> t
        self.bans = []         # [(t_fin, canal, masque)]
        self.incident = {}     # canal -> dict
        self.stats = []        # incidents vus
        self.compte = {"quarantaine": 0, "ban": 0}
        os.makedirs(dossier, exist_ok=True)

    # ------------------------------------------------------------------ connus
    def _cle(self, nick, ident):
        return nick.casefold() + "|" + ident.lstrip("~").casefold()

    def est_connu(self, nick, ident):
        return nick.casefold() in self.connus or self._cle(nick, ident) in self.connus

    def _ajoute_connu(self, nick, ident):
        avant = len(self.connus)
        self.connus.add(nick.casefold())
        self.connus.add(self._cle(nick, ident))
        if len(self.connus) != avant:
            self._connus_sale += 1
            if self._connus_sale >= 20:
                self.sauve_connus()

    def sauve_connus(self):
        self._connus_sale = 0
        if not self.connus_fichier:
            return
        tmp = self.connus_fichier + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sorted(self.connus), f)
        os.replace(tmp, self.connus_fichier)

    # ------------------------------------------------------------------ preuves
    @staticmethod
    def _utc(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    def _note(self, t, canal, quoi, hostmask="", texte="", brut="", detail=""):
        inc = self.incident.get(canal.casefold())
        if not inc or t - inc["dernier"] > INCIDENT_PAUSE:
            iid = datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%d-%H%M%S")
            nom = "incident-%s-%s.txt" % (iid, canal.lstrip("#&").casefold())
            inc = {"id": iid, "dernier": t, "fichier": os.path.join(self.dossier, nom),
                   "canal": canal, "clones": {}, "debut": t, "raisons": set()}
            self.incident[canal.casefold()] = inc
            self.stats.append(inc)
            self._limiter(t, canal)
            if self.alerte_a:
                quoi = ("Je bloque et je note les preuves" if self.peut_agir(canal)
                        else "Je ne suis pas op ici, je note seulement les preuves")
                self._alertes.append("PRIVMSG %s :\U0001f6a8 corky : nouvel incident sur %s (%s). %s "
                                     "dans logs/corky/preuves/." % (self.alerte_a, canal, nom, quoi))
            with open(inc["fichier"], "a", encoding="utf-8") as f:
                f.write("RAPPORT D'INCIDENT - flood / menaces / diffamation sur %s (réseau IRC Undernet)\n" % canal)
                f.write("Incident %s, début %s\n" % (iid, self._utc(t)))
                f.write("Noté automatiquement par le bot Millie : chaque ligne « brut » est copiée telle\n")
                f.write("que reçue du serveur IRC (nick!ident@adresse de connexion).\n")
                f.write("=" * 78 + "\n")
        inc["dernier"] = t
        if canal.casefold() in self.limite_fin:
            self.limite_fin[canal.casefold()] = (t + LIMITE_DUREE, canal)
        if detail:
            inc["raisons"].add(detail.split(" (")[0])
        nick, ident, host = _decoupe(hostmask) if hostmask else ("", "", "")
        if hostmask:
            inc["clones"].setdefault(nick, hostmask)
        evt = {"utc": self._utc(t), "epoch": round(t, 3), "incident": inc["id"],
               "canal": canal, "type": quoi, "nick": nick, "ident": ident,
               "host": host, "texte": texte, "detail": detail, "brut": brut}
        jour = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
        with open(os.path.join(self.dossier, jour + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(evt, ensure_ascii=False) + "\n")
        with open(inc["fichier"], "a", encoding="utf-8") as f:
            l = "[%s] %-11s %s" % (self._utc(t), quoi, hostmask or "")
            if texte:
                l += "\n      texte : " + texte
            if detail:
                l += "\n      action: " + detail
            if brut:
                l += "\n      brut  : " + brut
            f.write(l + "\n")

    # ------------------------------------------------------------------ actions
    def peut_agir(self, canal):
        cf = canal.casefold()
        return cf in (self.op if self.canaux_action is None else self.canaux_action)

    def _agit(self, canal):
        return self.actif and self.envoyer and self.peut_agir(canal)

    def _limiter(self, t, canal):
        cf = canal.casefold()
        if cf not in self.limites or not self.peut_agir(canal):
            return
        if cf not in self.limite_fin:
            self._alertes.append("MODE %s +l %d" % (canal, self.limites[cf]) if self._agit(canal) else "")
        self.limite_fin[cf] = (t + LIMITE_DUREE, canal)

    def _punir(self, t, canal, nick, hostmask, raison):
        cle = (canal.casefold(), nick.casefold())
        if t - self.punis.get(cle, -1e9) < 60:
            return []
        self.punis[cle] = t
        masque = masque_ban(hostmask)
        if not self._agit(canal):
            self._note(t, canal, "SIGNALE", hostmask, detail="à kickbannir %s (%s) - pas op ici" % (masque, raison))
            return []
        self.bans.append((t + BAN_DUREE, canal, masque))
        self.compte["ban"] += 1
        self._note(t, canal, "BAN", hostmask, detail="kickban %s 1 h (%s)" % (masque, raison))
        return ["MODE %s +b %s" % (canal, masque),
                "KICK %s %s :Botnet de corky (%s). *%s sort les griffes* \U0001f63e" % (canal, nick, raison, self.nom)]

    def expirations(self, t):
        out, reste = [], []
        for fin, canal, masque in self.bans:
            if t >= fin:
                if self.envoyer and self.peut_agir(canal):
                    out.append("MODE %s -b %s" % (canal, masque))
            else:
                reste.append((fin, canal, masque))
        self.bans = reste
        for cf, (fin, canal) in list(self.limite_fin.items()):
            if t >= fin:
                del self.limite_fin[cf]
                if self._agit(canal):
                    out.append("MODE %s -l" % canal)
        return out

    # ------------------------------------------------------------------ entrée
    def ligne(self, ligne, t=None):
        """Une ligne IRC brute (sans \\r\\n). Renvoie les commandes à envoyer."""
        t = time.time() if t is None else t
        out = self.expirations(t)
        if not ligne.startswith(":"):
            return out
        p = ligne.split(" ", 3)
        if len(p) < 3:
            return out
        source, cmd = p[0][1:], p[1].upper()
        nick = source.split("!", 1)[0]

        out += self._ligne(t, ligne, p, source, cmd, nick)
        if self._alertes:
            if self.envoyer:
                out += [a for a in self._alertes if a]
            self._alertes = []
        return out

    def _ligne(self, t, ligne, p, source, cmd, nick):
        out = []
        if cmd == "353" and " :" in ligne:          # NAMES : est-ce que j'ai le @ ?
            tete, noms = ligne.split(" :", 1)
            canal = tete.split()[-1].casefold()
            if any(n.casefold() == "@" + self.moi for n in noms.split()):
                self.op.add(canal)
            return out
        if cmd == "MODE" and len(p) == 4:
            return out + self._mode(t, p[2], p[3], ligne, source)
        if "!" not in source or nick.casefold() == self.moi:
            return out

        if cmd == "QUIT":
            raison = ligne.split(" :", 1)[1] if " :" in ligne else ""
            for inc in list(self.incident.values()):
                if nick in inc["clones"] and t - inc["dernier"] <= INCIDENT_PAUSE:
                    self._note(t, inc["canal"], "QUIT", source, texte=raison, brut=ligne)
            return out
        if cmd == "NICK":
            nouveau = p[2].lstrip(":")
            if nick.casefold() in self.profils:
                self.profils[nouveau.casefold()] = self.profils.pop(nick.casefold())
            return out

        canal = p[2].lstrip(":")
        if canal.casefold() not in self.canaux:
            return out
        if cmd == "JOIN":
            self._join(t, canal, nick, source, ligne)
            return out
        if cmd == "PRIVMSG" and len(p) == 4:
            msg = p[3][1:] if p[3].startswith(":") else p[3]
            return out + self._msg(t, canal, nick, source, msg, ligne)
        return out

    def _suspect(self, t, nick):
        return t - self.suspects.get(nick.casefold(), -1e9) < SUSPECT_VIE

    def _join(self, t, canal, nick, hostmask, brut):
        _, ident, host = _decoupe(hostmask)
        if self.fiable(nick, hostmask) or self.est_connu(nick, ident):
            self.profils[nick.casefold()] = (t, hostmask, False)
            return
        clone = profil_clone(nick, ident, host)
        self.profils[nick.casefold()] = (t, hostmask, clone)
        if clone:
            self.suspects[nick.casefold()] = t
            self._note(t, canal, "JOIN", hostmask, brut=brut,
                       detail="profil de clone (prénom anglais, ident au hasard, IP brute/hébergeur)")

    def _suivi_op(self, canal, modes, cibles):
        signe, i = "+", 0
        for c in modes:
            if c in "+-":
                signe = c
                continue
            if c in "vohbkeI" or (c == "l" and signe == "+"):
                if i < len(cibles) and c == "o" and cibles[i].casefold() == self.moi:
                    (self.op.add if signe == "+" else self.op.discard)(canal.casefold())
                i += 1

    def _mode(self, t, canal, reste, brut, source=""):
        """Moderateur (ou un autre) donne +v à un suspect -> Millie retire la voix."""
        if canal.casefold() not in self.canaux:
            return []
        args = reste.split()
        if not args:
            return []
        modes, cibles = args[0], args[1:]
        self._suivi_op(canal, modes, cibles)
        par_maitre = "!" in source and self.maitre(source.split("!", 1)[0], source)
        signe, i, out, retires = "+", 0, [], []
        for c in modes:
            if c in "+-":
                signe = c
                continue
            if c in "vohbklIe" and i < len(cibles):
                cible = cibles[i]
                i += 1
                if c == "v" and signe == "+" and par_maitre:
                    # un maître a voicé la personne à la main : elle est connue, on n'y touche plus
                    self.suspects.pop(cible.casefold(), None)
                    hm = self.profils.get(cible.casefold(), (0, cible + "!?@?", False))[1]
                    self._ajoute_connu(cible, _decoupe(hm)[1])
                elif c == "v" and signe == "+" and self._suspect(t, cible):
                    retires.append(cible)
        for cible in retires:
            hm = self.profils.get(cible.casefold(), (0, cible + "!?@?", True))[1]
            self.compte["quarantaine"] += 1
            self._note(t, canal, "QUARANTAINE", hm, brut=brut,
                       detail="voix retirée tout de suite (profil de clone, inconnu)")
        if retires and self._agit(canal):
            for k in range(0, len(retires), 6):
                lot = retires[k:k + 6]
                out.append("MODE %s -%s %s" % (canal, "v" * len(lot), " ".join(lot)))
        return out

    def _msg(self, t, canal, nick, hostmask, msg, brut):
        cf = canal.casefold()
        _, ident, _ = _decoupe(hostmask)
        if self.fiable(nick, hostmask):
            return []
        raison = signature(msg)
        connu = self.est_connu(nick, ident)
        if raison:
            # ligne du botnet : kickban même si le nick a déjà parlé (seuls maîtres et bots sont épargnés)
            self.suspects[nick.casefold()] = t
            self._note(t, canal, "MSG", hostmask, texte=msg, brut=brut, detail=raison)
            return self._punir(t, canal, nick, hostmask, raison)
        suspect = self._suspect(t, nick)
        if suspect:
            self._note(t, canal, "MSG", hostmask, texte=msg, brut=brut)
        # écho : même ligne par 2 nicks inconnus
        n = _norme(msg)
        if not connu and len(n) >= ECHO_MIN:
            liste = [d for d in self.dits.get(cf, []) if t - d[0] <= ECHO_T]
            liste.append((t, n, nick, hostmask, brut, msg))
            self.dits[cf] = liste
            pareils = [d for d in liste if d[1] == n]
            if len({d[2].casefold() for d in pareils}) >= 2:
                out = []
                for td, _, nk, hm, br, tx in pareils:
                    if nk.casefold() not in self.suspects:
                        self.suspects[nk.casefold()] = td
                        self._note(td, canal, "MSG", hm, texte=tx, brut=br,
                                   detail="même ligne collée par plusieurs nicks")
                    out += self._punir(t, canal, nk, hm, "même ligne en chœur")
                return out
        if not suspect:
            self._ajoute_connu(nick, ident)   # quelqu'un qui parle normalement
        return []

    # ------------------------------------------------------------------ commande
    def commande(self, msg):
        """!antiflood [on|off|etat] -> texte de réponse, ou None si pas pour nous."""
        m = msg.strip().split()
        if not m or m[0].casefold() != "!antiflood":
            return None
        arg = m[1].casefold() if len(m) > 1 else "etat"
        if arg == "on":
            self.actif = True
        elif arg == "off":
            self.actif = False
        etat = "ON" if self.actif else "OFF (je note les preuves sans agir)"
        return ("antiflood %s - %d incident(s), %d voix retirée(s), %d kickban(s), "
                "%d ban(s) en cours" % (etat, len(self.stats), self.compte["quarantaine"],
                                        self.compte["ban"], len(self.bans)))
