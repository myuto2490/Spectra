PRAGMA user_version = 1;
BEGIN TRANSACTION;
CREATE TABLE annotations (
    id TEXT PRIMARY KEY,
    paper_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    page INTEGER NOT NULL,
    quads TEXT NOT NULL,                -- [[x0, y0, x1, y1], …]（原文のページの座標）
    quote TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    comment_merged INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "annotations" VALUES('2d5b774f3a9a4129b1bcf68e415ff140',1,'highlight',0,'[[72.0, 90.0, 300.0, 104.0]]','Synthetic alpha page 1','yellow','ハイライトのコメント',1796733840.3239789,1796733840.3239789,0);
INSERT INTO "annotations" VALUES('250391c7201b401198948c944e8e86f6',1,'underline',1,'[[72.0, 120.0, 280.0, 132.0]]','Synthetic text','blue','',1796733840.3241532,1796733840.3241532,0);
INSERT INTO "annotations" VALUES('352e82f175bf45df8e5441e7e28d2bc3',2,'note',0,'[[400.0, 400.0, 400.0, 400.0]]','','pink','付箋のコメント',1796733840.324306,1796733840.324306,0);
CREATE TABLE notes (
    paper_id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    updated_at REAL,
    merged INTEGER NOT NULL DEFAULT 0   -- 同期で同時の編集を連結した
);
INSERT INTO "notes" VALUES(1,'ノートの本文（作り物）
2 行目',1796733840.323628,0);
CREATE TABLE trash (
        paper_id INTEGER PRIMARY KEY,
        trashed_at REAL NOT NULL
    );
INSERT INTO "trash" VALUES(3,1796733840.3252039);
CREATE INDEX annotations_paper ON annotations (paper_id);
COMMIT;
