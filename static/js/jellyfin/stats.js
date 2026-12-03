import { JELLYFIN_PAGE_SIZE } from './constants.js';

const TICKS_PER_SECOND = 10_000_000;

function getRangeWindow(range) {
  if (!range || !Number.isFinite(range.startTs) || !Number.isFinite(range.endTs)) {
    const year = new Date().getUTCFullYear();
    return { start: Date.UTC(year, 0, 1), end: Date.UTC(year + 1, 0, 1) };
  }
  return { start: range.startTs * 1000, end: range.endTs * 1000 };
}

function parsePlayDate(value) {
  if (typeof value !== 'string' || !value.trim()) {
    return null;
  }
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function getCoverId(song) {
  if (song.AlbumId && song.AlbumPrimaryImageTag) {
    return song.AlbumId;
  }
  if (song.ImageTags && song.ImageTags.Primary) {
    return song.Id;
  }
  return null;
}

function getArtists(song) {
  if (Array.isArray(song.ArtistItems) && song.ArtistItems.length) {
    return song.ArtistItems
      .filter((entry) => entry && entry.Name)
      .map((entry) => ({ key: entry.Id || entry.Name, name: entry.Name }));
  }
  if (Array.isArray(song.Artists) && song.Artists.length) {
    return song.Artists.filter(Boolean).map((name) => ({ key: name, name }));
  }
  if (song.AlbumArtist) {
    return [{ key: song.AlbumArtist, name: song.AlbumArtist }];
  }
  return [];
}

// jellyfin only keeps a play count and the last played date per song, so a song
// counts toward the range when its last play falls inside it, with every play it has
export async function collectJellyfinStats(api, progressCallback = () => {}, range = null) {
  const artistPlays = new Map();
  const artistNames = new Map();
  const genrePlayCounts = Object.create(null);
  const albumPlayCounts = new Map();
  const topSongs = [];
  const { start: rangeStartMs, end: rangeEndMs } = getRangeWindow(range);
  let totalSec = 0;
  let scanned = 0;
  let startIndex = 0;

  progressCallback(0, 'Signing in', 'songs');
  await api.authenticate();

  function processSong(song) {
    const playCount = Number(song.UserData?.PlayCount) || 0;
    if (!playCount) {
      return;
    }
    const coverArtId = getCoverId(song);

    getArtists(song).forEach(({ key, name }) => {
      artistNames.set(key, name);
      artistPlays.set(key, (artistPlays.get(key) || 0) + playCount);
    });

    topSongs.push({
      title: song.Name || '',
      plays: playCount,
      albumId: song.AlbumId || null,
      coverArtId,
    });

    if (song.AlbumId) {
      const albumEntry = albumPlayCounts.get(song.AlbumId) || {
        plays: 0,
        name: song.Album || '',
        coverArtId,
      };
      albumEntry.plays += playCount;
      if (!albumEntry.coverArtId && coverArtId) {
        albumEntry.coverArtId = coverArtId;
      }
      albumPlayCounts.set(song.AlbumId, albumEntry);
    }

    const genre = Array.isArray(song.Genres) ? (song.Genres[0] || '').trim() : '';
    if (genre) {
      genrePlayCounts[genre] = (genrePlayCounts[genre] || 0) + playCount;
    }

    const seconds = (Number(song.RunTimeTicks) || 0) / TICKS_PER_SECOND;
    totalSec += seconds * playCount;
  }

  // songs come back most recently played first, so stop once a page reaches
  // songs last played before the range starts
  let reachedStart = false;
  while (!reachedStart) {
    const batch = await api.fetchPlayedSongs(startIndex, JELLYFIN_PAGE_SIZE);
    for (const song of batch) {
      const playedAt = parsePlayDate(song.UserData?.LastPlayedDate);
      if (playedAt === null) {
        continue;
      }
      if (playedAt < rangeStartMs) {
        reachedStart = true;
        break;
      }
      if (playedAt < rangeEndMs) {
        processSong(song);
      }
    }
    scanned += batch.length;
    startIndex += JELLYFIN_PAGE_SIZE;
    if (batch.length < JELLYFIN_PAGE_SIZE) {
      reachedStart = true;
    }
    const progress = Math.min(90, (scanned / 10000) * 80);
    progressCallback(progress, `Fetched ${scanned} songs`, 'songs');
  }

  progressCallback(90, 'Building final objects', 'wrap');

  const sortedArtists = [...artistPlays.entries()]
    .filter(([key]) => (artistNames.get(key) || key).toLowerCase() !== 'various artists')
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10)
    .map(([key, plays]) => [artistNames.get(key) || key, plays]);

  const sortedSongs = topSongs
    .sort((a, b) => b.plays - a.plays)
    .slice(0, 10)
    .map((song) => ({
      title: song.title || 'Unknown track',
      coverArtId: song.coverArtId || null,
      albumId: song.albumId || null,
    }));

  const sortedAlbums = [...albumPlayCounts.entries()]
    .sort((a, b) => b[1].plays - a[1].plays)
    .slice(0, 10)
    .map(([id, entry]) => ({
      name: entry.name || 'Unknown album',
      id,
      coverArtId: entry.coverArtId || null,
    }));

  const topGenresByPlays = Object.entries(genrePlayCounts).sort((a, b) => b[1] - a[1]).slice(0, 5);

  progressCallback(100, 'Done', 'complete');

  return {
    username: api.user,
    listeningTime: totalSec,
    topArtistsByPlays: sortedArtists,
    topSongsByPlaycount: sortedSongs,
    topAlbumsByPlaycount: sortedAlbums,
    albumBasedStats: {
      topGenresByPlays,
    },
    period: range || null,
  };
}
