# Changelog

## Unreleased

- Move between wallpapers with the arrow keys or the side buttons, in the
  details and in full screen. In full screen, Enter applies the picture shown.
- Remove Duplicates, in the main menu, moves identical copies in personal
  folders and downloads to the trash and keeps favorites, collections and
  credits.
- Downloaded wallpapers can be moved to the trash, one from its details or
  several with the selection button in Downloads. The current wallpaper is
  never removed, and a restored file gets its favorite and credits back.
- Downloads lists every downloaded wallpaper again, including those whose
  only copy is in a personal folder after Remove Duplicates.
- Memory used by full-screen pictures goes back to the system when the
  viewer closes. Going back to the previous picture no longer decodes it
  again, and a decode finishing after the viewer closed stops there.
- PNG, WebP, AVIF and other formats decoded at full size are limited to
  64 megapixels; JPEG keeps the larger limit.
- A full disk or an unreadable cache no longer marks a wallpaper as invalid;
  only a picture that cannot be decoded is.
- Downloading a picture whose full resolution was already loaded no longer
  leaves a second copy in the cache.
- Duplicate removal skips a copy whose kept file disappeared, and a busy
  library database no longer stops the batch.

- The interface is available in the 29 BigCommunity languages. Catalogs
  follow each language's GNOME terminology and plural rules; the desktop
  entry and AppStream summary are localized as well. Checked in German,
  Hebrew (right-to-left), Japanese and Russian sessions.

- Reading exposes a labeled Sources button and groups sources by category.
  Category changes and confirmed removal are available on each source;
  adding or moving sources offers existing categories alongside free entry.
  Category names reuse matching Unicode capitalization and whitespace.

- Reading accepts bare website addresses and discovers same-origin RSS/Atom
  links without loading scripts or embedded resources. Phoronix root
  addresses use its official feed directly, avoiding homepage access errors.
- Source errors distinguish missing feeds and sites refusing access, with
  guidance to enter a direct RSS/Atom address.

- Online server errors (HTTP 5xx, including Wallhaven's 521) identify a
  service outage and suggest trying later, retaining the status and retry
  button in the existing GNOME error page.

## 1.1.0 (2026-10-21)

- Local Arch/BigCommunity builds use the reviewed Git snapshot instead of
  fetching upstream, so unpushed changes can be installed through pacman.

- Optional Reading section for RSS 2 and Atom, enabled in Preferences.
  Native GNOME navigation, topic filters, search, read/unread state and
  bounded offline caching. Only explicit actions contact sources; article
  pages, scripts, images and tracking resources are never fetched by the
  reader. Source updates run independently of cached searches.
- Feed XML rejects DTDs and entities. Feed connections require public
  HTTPS destinations and keep the same-origin redirect policy.
- Reading follows the system theme and locale, with Brazilian Portuguese
  translations; wallpaper controls and the GNOME desktop backend are retained.
- Feed dates outside the local calendar's range show the unknown-date label
  instead of interrupting article rows.

- HTTPS redirects keep the original host and port on direct and proxy
  connections; unsafe or malformed URLs are rejected before being fetched.
- Invalid links in provider responses are handled as provider errors or
  omitted from display, rather than leaking URL parser exceptions.
- Concurrent API requests reserve separate future rate-limit windows;
  already cancelled requests never open a connection.

Speed that does not depend on the size of the library.

- The gallery reads only the rows on screen; searches and section changes
  run off the main loop and drop the queries they outdate.
- Sidebar counts are recomputed only when the library changes, in a few
  passes over a new index.
- Large batches of new images are probed in worker processes; folder scans
  read directory entries instead of checking each file.
- Online sources reuse their HTTPS connections and cache name lookups,
  asking for IPv4 and IPv6 addresses separately (some resolvers stall
  for seconds on simultaneous lookups). Online thumbnails load in their
  own, wider pool. The first thumbnails of a source appear in about 1 to
  1.5 s instead of 6 to 7 s on such a network.
- System wallpapers installed by a package show the license that package
  declares, with a link to the license text it installed.
- Automatic change filters in SQL, skips sorting when it shuffles, checks
  only the files that go into the slideshow and no longer rewrites a full
  slideshow after every indexing.

## 1.0.0 (2026-10-14)

First release.

- Wallpapers from the BigLinux packages (`biglinux-wallpapers-base` and
  `extra-biglinux-wallpapers`), with their declared license.
- Downloads keep the title their source gave them; paths under the home
  folder are shown as `~/…`.
- AppStream metainfo for software centers.

## 0.5.0

- Automatic change through GNOME's slideshow XML.
- Bing image of the day and Wikimedia Commons picture of the day, with
  author and license where the source gives them.
- Providers are generic in the interface (sort orders, search,
  attribution).

## 0.4.0

- Full-resolution previews of online wallpapers, kept in a pruned cache.
- Full-screen viewer: as wallpaper, whole image, actual size.
- Wallhaven searches sorted by relevance.

## 0.3.0

- User collections mixing local and online wallpapers.

## 0.2.0

- Wallhaven browsing, verified downloads, online favorites.

## 0.1.0

- Local library: system catalogs, personal folders, filters, duplicates,
  favorites, apply and restore on GNOME.
