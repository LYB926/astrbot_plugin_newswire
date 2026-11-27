"""Realistic offline XML fixtures reproducing all 5 RSS sources' quirks."""

from __future__ import annotations

TECHPOWERUP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>TechPowerUp News</title>
    <item>
      <title>AMD RDNA 5 GFX13 Patches Land in Linux 7.5 Kernel</title>
      <link>https://www.techpowerup.com/330001/amd-rdna-5-gfx13-linux-7-5?utm_source=rss&amp;ref=home</link>
      <guid>https://www.techpowerup.com/330001/</guid>
      <pubDate>Fri, 27 Nov 2026 05:15:00 +0000</pubDate>
      <description><![CDATA[<img src="https://www.techpowerup.com/img/rdna5_thm.jpg" /> AMD engineers have merged initial GFX13 display and compute blocks for RDNA 5 GPUs into Linux 7.5 with PCIe Gen 5 support.]]></description>
      <enclosure url="https://www.techpowerup.com/img/rdna5_full.jpg" length="123456" type="image/jpeg" />
    </item>
    <item>
      <title>Black Friday Deals Start at $99 for Countertop Water Filter</title>
      <link>https://www.techpowerup.com/330002/black-friday-water-filter</link>
      <guid>https://www.techpowerup.com/330002/</guid>
      <pubDate>Fri, 27 Nov 2026 04:00:00 +0000</pubDate>
      <description>Save big on this RO system for Black Friday.</description>
    </item>
  </channel>
</rss>
"""

TOMSHARDWARE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:media="http://search.yahoo.com/mrss/"
     xmlns:cf="http://www.futureplc.com/rss/custom-fields">
  <channel>
    <title>Tom's Hardware</title>
    <item>
      <title>AMD RDNA 5 GFX13 Architecture Detailed in Linux 7.5 Kernel Commit</title>
      <link>https://www.tomshardware.com/pc-components/gpus/amd-rdna-5-gfx13-linux/</link>
      <guid>th-9001</guid>
      <pubDate>Fri, 27 Nov 2026 06:00:00 +0000</pubDate>
      <dc:creator>Anton Shilov</dc:creator>
      <dc:description>&lt;p&gt;Anton Shilov is a veteran hardware journalist covering semiconductors.&lt;/p&gt;</dc:description>
      <category>GPUs</category>
      <category>Linux</category>
      <cf:isPaid>false</cf:isPaid>
      <cf:isSponsored>false</cf:isSponsored>
      <media:content url="https://cdn.mos.cms.futurecdn.net/rdna5-1920.jpg" medium="image" width="1920" />
      <description>New kernel patches reveal GFX13 display engine changes ahead of 2027 launch.</description>
      <content:encoded><![CDATA[<article><p>AMD's next-generation RDNA 5 (GFX13) GPU architecture has surfaced in Linux 7.5 patches with 32 Gbps GDDR7 memory controller hints and reworked ray tracing units.</p><p>Follow Tom's Hardware on Google News to stay up to date.</p></article>]]></content:encoded>
    </item>
    <item>
      <title>Exclusive Wafer Yield Analysis for TSMC A16</title>
      <link>https://www.tomshardware.com/tech-industry/tsmc-a16-premium</link>
      <guid>th-9002</guid>
      <pubDate>Fri, 27 Nov 2026 05:30:00 +0000</pubDate>
      <category>Semiconductors</category>
      <cf:isPaid>true</cf:isPaid>
      <description>Deep dive behind Tom's Hardware Premium paywall.</description>
      <content:encoded><![CDATA[<article><p>Premium content.</p></article>]]></content:encoded>
    </item>
    <item>
      <title>Crucial T705 2TB SSD drops to $189 for Black Friday</title>
      <link>https://www.tomshardware.com/pc-components/ssds/crucial-t705-deal</link>
      <guid>th-9003</guid>
      <pubDate>Fri, 27 Nov 2026 05:10:00 +0000</pubDate>
      <category>SSDs</category>
      <cf:isPaid>false</cf:isPaid>
      <description>Great Gen 5 SSD discount.</description>
      <content:encoded><![CDATA[<article><p>View Deal at Amazon. View Deal at Newegg.</p></article>]]></content:encoded>
    </item>
  </channel>
</rss>
"""

WCCFTECH_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <title>Wccftech</title>
    <item>
      <title>NVIDIA GeForce RTX 5080 SUPER 24GB Reportedly Enters Validation With 32 Gbps GDDR7</title>
      <link>https://wccftech.com/nvidia-rtx-5080-super-24gb-validation/</link>
      <guid>https://wccftech.com/?p=88801</guid>
      <pubDate>Fri, 27 Nov 2026 05:45:00 +0000</pubDate>
      <category>Hardware</category>
      <category>GPUs</category>
      <media:content url="https://cdn.wccftech.com/wp-content/uploads/2026/11/rtx5080s-1456.jpg" width="1456" />
      <description>Board partners have received early GB203-450 validation kits paired with 3GB GDDR7 modules […]</description>
      <content:encoded><![CDATA[<p>Board partners have received early GB203-450 validation kits paired with 3GB GDDR7 modules reaching 24 GB VRAM and 400W TGP […]</p>]]></content:encoded>
    </item>
    <item>
      <title>Elden Ring Nightreign Gets Free Cosmetic Patch</title>
      <link>https://wccftech.com/elden-ring-cosmetic-patch/</link>
      <guid>https://wccftech.com/?p=88802</guid>
      <pubDate>Fri, 27 Nov 2026 05:00:00 +0000</pubDate>
      <category>Gaming</category>
      <description>New outfits arrive this weekend.</description>
    </item>
    <item>
      <title>OLED Gaming Monitor Hits Lowest Price Today</title>
      <link>https://wccftech.com/oled-monitor-deal/</link>
      <guid>https://wccftech.com/?p=88803</guid>
      <pubDate>Fri, 27 Nov 2026 04:30:00 +0000</pubDate>
      <category>Hardware</category>
      <category>Deals</category>
      <description>Save $200 today.</description>
    </item>
  </channel>
</rss>
"""

# Note leading blank lines reproducing real KitGuru XML quirk!
KITGURU_XML = """

<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>KitGuru</title>
    <item>
      <title>Noctua Unveils Next-Gen NH-D15 G2 Chromax.Black Cooler at $159</title>
      <link>https://www.kitguru.net/components/cooling/noctua-nh-d15-g2-chromax/</link>
      <guid>https://www.kitguru.net/?p=77701</guid>
      <pubDate>Fri, 27 Nov 2026 04:50:00 +0000</pubDate>
      <category>Cooling</category>
      <category>PC Hardware</category>
      <description>Noctua expands its flagship dual-tower air cooler lineup in all-black finish.</description>
      <content:encoded><![CDATA[<p><img src="https://www.kitguru.net/wp-content/uploads/2026/11/nhd15g2.jpg" />Noctua officially launched the NH-D15 G2 chromax.black with eight heatpipes and dual NF-A14x25r G2 fans priced at $159.90.</p>]]></content:encoded>
    </item>
    <item>
      <title>Hollow Knight Silksong Soundtrack Vinyl Announced</title>
      <link>https://www.kitguru.net/gaming/silksong-vinyl/</link>
      <guid>https://www.kitguru.net/?p=77702</guid>
      <pubDate>Fri, 27 Nov 2026 04:20:00 +0000</pubDate>
      <category>Software &amp; Gaming</category>
      <description>Collectible vinyl set launches next spring.</description>
      <content:encoded><![CDATA[<p>Fans can pre-order the 2LP soundtrack edition.</p>]]></content:encoded>
    </item>
  </channel>
</rss>
"""

# Note missing <guid> and ISO 8601 +00:00 date reproducing real Guru3D quirk!
GURU3D_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Guru3D</title>
    <item>
      <title>AMD RDNA 5 GFX13 Support Begins Appearing in Linux 7.5</title>
      <link>https://www.guru3d.com/story/amd-rdna-5-gfx13-linux-75/</link>
      <pubDate>2026-11-27T05:30:00+00:00</pubDate>
      <description>Early Linux 7.5 patches confirm AMD GFX13 graphics IP blocks for upcoming RDNA 5 GPUs.</description>
    </item>
    <item>
      <title>Kioxia Announces PCIe 5.0 Exceria Pro G2 NVMe SSD Reaching 14,500 MB/s</title>
      <link>https://www.guru3d.com/story/kioxia-exceria-pro-g2-pcie5-ssd/</link>
      <pubDate>2026-11-27T03:00:00+00:00</pubDate>
      <description>Kioxia unveils its 218-layer BiCS8 PCIe 5.0 x4 NVMe SSD in 1TB, 2TB, and 4TB capacities with up to 14,500 MB/s sequential read.</description>
    </item>
  </channel>
</rss>
"""
