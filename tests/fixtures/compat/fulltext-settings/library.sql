PRAGMA user_version = 1;
BEGIN TRANSACTION;
CREATE TABLE collection_papers (
        collection_id INTEGER NOT NULL REFERENCES collections (id) ON DELETE CASCADE,
        paper_id INTEGER NOT NULL REFERENCES papers (id) ON DELETE CASCADE,
        PRIMARY KEY (collection_id, paper_id)
    );
INSERT INTO "collection_papers" VALUES(1,1);
INSERT INTO "collection_papers" VALUES(1,2);
CREATE TABLE collections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL
    );
INSERT INTO "collections" VALUES(1,'Reading list');
INSERT INTO "collections" VALUES(2,'Empty collection');
CREATE TABLE papers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sha256 TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        source_path TEXT NOT NULL DEFAULT '',
        page_count INTEGER NOT NULL DEFAULT 0,
        added_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_opened_at REAL,
        favorite INTEGER NOT NULL DEFAULT 0,
        meta_status TEXT NOT NULL DEFAULT 'pending',
        meta_source TEXT NOT NULL DEFAULT '',
        edited TEXT NOT NULL DEFAULT '[]',
        title TEXT NOT NULL DEFAULT '',
        authors TEXT NOT NULL DEFAULT '[]',
        year INTEGER,
        venue TEXT NOT NULL DEFAULT '',
        volume TEXT NOT NULL DEFAULT '',
        issue TEXT NOT NULL DEFAULT '',
        pages TEXT NOT NULL DEFAULT '',
        doi TEXT NOT NULL DEFAULT '',
        arxiv_id TEXT NOT NULL DEFAULT '',
        abstract TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT ''
    );
INSERT INTO "papers" VALUES(1,'47e74914f0495a2a9799572c4efd3396f729f4471ce434691e28ba7cf27a3cd1','alpha.pdf','/compat/pdfs/alpha.pdf',3,1796733840.588438,1796733840.5936589,NULL,1,'done','manual','["authors", "title", "year"]','Synthetic Paper Alpha','[{"family": "Tester", "given": "Ada"}, {"family": "Sample", "given": "Bo"}]',2024,'','','','','','','','');
INSERT INTO "papers" VALUES(2,'4022ab3eb5d7b43d113d9a1d68da4affa740bdeb6efe992e85040ba67e89e4f3','beta.pdf','/compat/pdfs/beta.pdf',2,1796733840.5902941,1796733840.5924139,NULL,0,'pending','arxiv','[]','Synthetic Paper Beta','[]',2023,'','','','','','0000.00000','','');
INSERT INTO "papers" VALUES(3,'2764306dae5e40a3ea101e1024ef247721546794bba90cbd130e709611ba6dd4','gamma.pdf','/compat/pdfs/gamma.pdf',1,1796733840.591816,1796733840.592562,NULL,0,'pending','heuristic','[]','Synthetic Paper Gamma (trashed)','[]',NULL,'','','','','','','','');
INSERT INTO "papers" VALUES(4,'c0c380dcd3e935d39d755f7bf13607e88db28228c2d80ba30e1a189c2c160d3b','delta.pdf','',1,1796733840.614284,1796733840.6227961,NULL,0,'done','heuristic','[]','Synthetic Paper Delta (from B)','[]',NULL,'','','','','','','','');
CREATE TABLE translations (
        paper_id INTEGER PRIMARY KEY REFERENCES papers (id) ON DELETE CASCADE,
        model TEXT NOT NULL DEFAULT '',
        formality TEXT NOT NULL DEFAULT '',
        first_page INTEGER NOT NULL DEFAULT 0,
        last_page INTEGER,
        options TEXT NOT NULL DEFAULT '{}',
        segments INTEGER NOT NULL DEFAULT 0,
        untranslated INTEGER NOT NULL DEFAULT 0,
        chars INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL
    );
INSERT INTO "translations" VALUES(1,'gemini-3.5-flash-lite','plain',0,NULL,'{"translate_captions": true}',12,1,345,1700000000.0);
CREATE INDEX papers_doi ON papers (doi);
CREATE INDEX papers_arxiv ON papers (arxiv_id);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('papers',4);
INSERT INTO "sqlite_sequence" VALUES('collections',2);
COMMIT;
