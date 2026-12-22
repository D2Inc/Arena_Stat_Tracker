# Arena Stat Tracker privacy note

Arena Stat Tracker is free and runs on your own PC. It has no account, no ads and no analytics.

## What stays on your PC

Everything the tracker reads and works out stays in its data folder on your PC (the
**Data folder** button opens it): your Arena log, your games, decks, ranks, opponents' names
and decks, and your stats dashboard. Nothing in that folder is uploaded unless you turn on
sharing (below).

## What the app connects to

| When | Where | What is sent |
|---|---|---|
| Once a day, to check for updates (not in the Microsoft Store version, which the Store updates) | GitHub (`api.github.com`, `github.com`) | A normal web request for the latest release. No data about you or your games. |
| When you press **Update meta**, or (not in the Microsoft Store version) when the deck guess is on and its saved meta is over 3 days old | MTGGoldfish (`www.mtggoldfish.com`) | A normal request for the public Standard metagame page. No data about you or your games. |
| Only if you turn on sharing | The shuffle study's Google Form (`docs.google.com`) | Your shared games, as described below. |

Like any website, GitHub, MTGGoldfish and Google can see your IP address when the app
contacts them.

## Sharing for the shuffle study (off unless you turn it on)

**Sharing...** in the app opens a consent screen. Nothing is sent until you press
**Share my games**.

**Sent for each finished game:** your deck's cards, opening hands and mulligans, the cards you
drew and when, play or draw, the result, the queue, your rank, the number of turns and when
the game started.

**Never sent:** your Arena name or account id, opponents' names, deck names, Arena's match
ids, your log file, or anything else on your PC. Match ids are replaced with codes made from
a secret key that never leaves your PC.

Your games are grouped under a random id made for this install. It isn't linked to your name,
your Arena account or your email.

**Where it goes:** a Google Form owned by the study. Responses are kept in a Google Sheet that
only the study can see. Combined results, never single players' games, may be published.

**Turning it off:** press **Turn off** in the same screen to stop sending.
**Turn off and delete** also sends a delete request for your random id. The study then drops
every game sent under that id from its data.

**Show me an example** saves an exact copy of what would be sent, so you can check it before
you turn sharing on.

## Uninstalling

Uninstall from Windows Settings > Apps.

- **Microsoft Store version:** Windows deletes the app's data folder, stats included. To keep
  a copy, press **Data folder** and copy that folder somewhere else first.
- **Regular installer:** your data folder is kept in case you reinstall. Delete it yourself if
  you want your local stats gone too.

The first time the Store version starts on a PC that has the regular version, it copies that
version's data folder, settings included. After that the two keep separate stats.

## Questions

Open an issue on the [Arena_Stat_Tracker GitHub page](https://github.com/D2Studios/Arena_Stat_Tracker/issues).
