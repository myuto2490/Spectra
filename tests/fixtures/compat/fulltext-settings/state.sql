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
INSERT INTO "annotations" VALUES('9655f5bd0aaf4932a2af2a93186a8cab',1,'highlight',0,'[[72.0, 90.0, 300.0, 104.0]]','Synthetic alpha page 1','yellow','ハイライトのコメント',1796733840.5931289,1796733840.5931289,0);
INSERT INTO "annotations" VALUES('c0cf924f37d142279ddc317ee8b31e46',1,'underline',1,'[[72.0, 120.0, 280.0, 132.0]]','Synthetic text','blue','',1796733840.5932999,1796733840.5932999,0);
INSERT INTO "annotations" VALUES('00f1d3e9fd844058b69fbdc48666e7c8',2,'note',0,'[[400.0, 400.0, 400.0, 400.0]]','','pink','付箋のコメント',1796733840.5934629,1796733840.5934629,0);
CREATE TABLE notes (
    paper_id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    updated_at REAL,
    merged INTEGER NOT NULL DEFAULT 0   -- 同期で同時の編集を連結した
);
INSERT INTO "notes" VALUES(1,'ノートの本文（作り物）
2 行目',1796733840.592819,0);
CREATE TABLE trash (
        paper_id INTEGER PRIMARY KEY,
        trashed_at REAL NOT NULL
    );
INSERT INTO "trash" VALUES(3,1796733840.5941451);
CREATE INDEX annotations_paper ON annotations (paper_id);
COMMIT;
