import { readLocal, writeLocal } from '../storage.js';
import { buildRandomSalt, normaliseServerUrl } from '../navidrome/helpers.js';
import {
  JELLYFIN_CLIENT_NAME,
  JELLYFIN_CLIENT_VERSION,
  JELLYFIN_COVER_MAX_WIDTH,
  JELLYFIN_DEVICE_ID_KEY,
  JELLYFIN_DEVICE_NAME,
} from './constants.js';

// a stable id per browser, so signing in again replaces the old session in
// jellyfin's device list instead of adding a new one every time
let cachedDeviceId = null;

function getDeviceId() {
  if (cachedDeviceId) {
    return cachedDeviceId;
  }
  let deviceId = readLocal(JELLYFIN_DEVICE_ID_KEY);
  if (!deviceId || !/^[a-f0-9]{16,64}$/.test(deviceId)) {
    deviceId = buildRandomSalt(32);
    writeLocal(JELLYFIN_DEVICE_ID_KEY, deviceId);
  }
  cachedDeviceId = deviceId;
  return deviceId;
}

function quote(value) {
  return `"${encodeURIComponent(value)}"`;
}

export class JellyfinApi {
  constructor(serverUrl, username, password) {
    this.root = normaliseServerUrl(serverUrl);
    this.user = username;
    this.password = password;
    this.token = null;
    this.userId = null;
  }

  authHeader() {
    const parts = [
      `Client=${quote(JELLYFIN_CLIENT_NAME)}`,
      `Device=${quote(JELLYFIN_DEVICE_NAME)}`,
      `DeviceId=${quote(getDeviceId())}`,
      `Version=${quote(JELLYFIN_CLIENT_VERSION)}`,
    ];
    if (this.token) {
      parts.push(`Token=${quote(this.token)}`);
    }
    return `MediaBrowser ${parts.join(', ')}`;
  }

  async authenticate() {
    if (this.token) {
      return this.token;
    }
    let response;
    try {
      response = await fetch(`${this.root}/Users/AuthenticateByName`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
          Authorization: this.authHeader(),
        },
        body: JSON.stringify({ Username: this.user, Pw: this.password || '' }),
      });
    } catch (error) {
      throw new Error('Unable to reach your Jellyfin server. Check the URL, and that it uses https.');
    }
    if (response.status === 401 || response.status === 403) {
      throw new Error('Jellyfin sign in failed. Check the username and password.');
    }
    if (!response.ok) {
      throw new Error(`Jellyfin sign in failed (${response.status} - ${response.statusText})`);
    }
    let payload;
    try {
      payload = await response.json();
    } catch (error) {
      throw new Error("Jellyfin returned an invalid response. Is that the right server url?");
    }
    if (!payload || typeof payload.AccessToken !== 'string' || !payload.User || !payload.User.Id) {
      throw new Error('Jellyfin sign in returned no token.');
    }
    this.token = payload.AccessToken;
    this.userId = payload.User.Id;
    if (payload.User.Name) {
      this.user = payload.User.Name;
    }
    return this.token;
  }

  async request(path, params = null) {
    await this.authenticate();
    const query = params ? `?${params.toString()}` : '';
    let response;
    try {
      response = await fetch(`${this.root}${path}${query}`, {
        method: 'GET',
        headers: { Accept: 'application/json', Authorization: this.authHeader() },
      });
    } catch (error) {
      throw new Error('Unable to reach your Jellyfin server. Check the URL and network settings.');
    }
    if (!response.ok) {
      throw new Error(`Jellyfin request failed (${response.status} - ${response.statusText})`);
    }
    return response;
  }

  async requestJson(path, params = null) {
    const response = await this.request(path, params);
    try {
      return await response.json();
    } catch (error) {
      throw new Error('Jellyfin returned an invalid response.');
    }
  }

  // played songs, most recently played first
  async fetchPlayedSongs(startIndex, limit) {
    await this.authenticate();
    const params = new URLSearchParams({
      userId: this.userId,
      IncludeItemTypes: 'Audio',
      Recursive: 'true',
      Filters: 'IsPlayed',
      SortBy: 'DatePlayed',
      SortOrder: 'Descending',
      Fields: 'Genres',
      EnableUserData: 'true',
      EnableTotalRecordCount: 'false',
      StartIndex: String(startIndex),
      Limit: String(limit),
    });
    const payload = await this.requestJson('/Items', params);
    return Array.isArray(payload?.Items) ? payload.Items : [];
  }

  async fetchCoverArt(id) {
    if (!id) {
      return null;
    }
    const params = new URLSearchParams({ maxWidth: String(JELLYFIN_COVER_MAX_WIDTH), quality: '90' });
    const response = await this.request(`/Items/${encodeURIComponent(id)}/Images/Primary`, params);
    return response.blob();
  }

  async ping() {
    await this.authenticate();
    return true;
  }
}
