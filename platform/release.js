const releaseStatus = document.querySelector('#release-status');
const packages = { workbuddy: 'cineos-workbuddy.zip', plugins: 'cineos-plugins.zip' };

async function loadRelease() {
  try {
    const response = await fetch('./version.json', { cache: 'no-store' });
    if (!response.ok) throw new Error('Version unavailable');
    const manifest = await response.json();
    if (manifest.name !== 'cineos' || manifest.manifest_schema !== 1 ||
        typeof manifest.version !== 'string' || !/^\d{1,5}\.\d{1,5}\.\d{1,5}$/.test(manifest.version)) {
      throw new Error('Invalid release manifest');
    }
    for (const filename of Object.values(packages)) {
      const digest = manifest.files?.[filename];
      if (typeof digest !== 'string' || !/^[a-f0-9]{64}$/.test(digest)) throw new Error('Missing checksum');
    }
    for (const [id, filename] of Object.entries(packages)) {
      const link = document.getElementById(id);
      link.href = `./releases/${manifest.version}/${filename}`;
      link.download = filename;
    }
    releaseStatus.textContent = `最新版本 ${manifest.version}。需要 Python 3.10 或更新版本。`;
  } catch {
    releaseStatus.textContent = '暂时无法读取平台版本。可以查看安装说明后重试。';
  }
}

document.querySelector('#copy').addEventListener('click', async () => {
  const status = document.querySelector('#copy-status');
  try {
    await navigator.clipboard.writeText(document.querySelector('#install-prompt').textContent.trim());
    status.textContent = '安装指令已复制。';
  } catch {
    status.textContent = '请选中上方的安装指令并复制。';
  }
});

void loadRelease();
