package org.nokvo.dine.rider

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

/**
 * Positions that have not reached the server yet.
 *
 * ⚠️ THIS IS THE DIFFERENCE BETWEEN "STREAMS" AND "STREAMS FOR SURE. A rider
 * goes under a flyover, into a basement kitchen, through the dead patch on the
 * ring road. Without somewhere to put a fix that failed to send, every one of
 * those is a hole in the diner's map — and the holes are exactly where the
 * rider was hardest to guess at.
 *
 * ⚠️ SQLite RATHER THAN A LIST IN MEMORY, FOR THE SAME REASON. A foreground
 * service survives Doze but it does not survive the process being killed for
 * memory, and an in-memory queue would lose precisely the backlog that a long
 * dead zone had built up.
 *
 * Bounded: `CAP` rows, oldest dropped first. A queue that grows without limit
 * on a phone with no signal for an hour is a different bug, and the oldest
 * position is the least useful one to keep.
 */
class PingQueue(context: Context) : SQLiteOpenHelper(context, "pings.db", null, 1) {

    companion object {
        private const val CAP = 500
        const val TABLE = "pending"
    }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE $TABLE (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT, " +
                "token TEXT NOT NULL, " +
                "lat REAL NOT NULL, " +
                "lng REAL NOT NULL, " +
                "accuracy REAL, " +
                "at INTEGER NOT NULL)"
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, old: Int, new: Int) {
        // Nothing worth migrating: a queue is in-flight data, not a record.
        db.execSQL("DROP TABLE IF EXISTS $TABLE")
        onCreate(db)
    }

    data class Fix(
        val id: Long,
        val token: String,
        val lat: Double,
        val lng: Double,
        val accuracy: Float?,
        val at: Long,
    )

    @Synchronized
    fun add(token: String, lat: Double, lng: Double, accuracy: Float?) {
        val values = ContentValues().apply {
            put("token", token)
            put("lat", lat)
            put("lng", lng)
            if (accuracy != null) put("accuracy", accuracy) else putNull("accuracy")
            put("at", System.currentTimeMillis())
        }
        writableDatabase.insert(TABLE, null, values)
        writableDatabase.execSQL(
            "DELETE FROM $TABLE WHERE id NOT IN " +
                "(SELECT id FROM $TABLE ORDER BY id DESC LIMIT $CAP)"
        )
    }

    /** Oldest first: the diner's trail should be drawn in the order it happened. */
    @Synchronized
    fun peek(limit: Int): List<Fix> {
        val fixes = mutableListOf<Fix>()
        readableDatabase.query(
            TABLE, null, null, null, null, null, "id ASC", limit.toString()
        ).use { row ->
            while (row.moveToNext()) {
                fixes.add(
                    Fix(
                        id = row.getLong(row.getColumnIndexOrThrow("id")),
                        token = row.getString(row.getColumnIndexOrThrow("token")),
                        lat = row.getDouble(row.getColumnIndexOrThrow("lat")),
                        lng = row.getDouble(row.getColumnIndexOrThrow("lng")),
                        accuracy = row.getColumnIndexOrThrow("accuracy").let { column ->
                            if (row.isNull(column)) null else row.getFloat(column)
                        },
                        at = row.getLong(row.getColumnIndexOrThrow("at")),
                    )
                )
            }
        }
        return fixes
    }

    @Synchronized
    fun drop(id: Long) {
        writableDatabase.delete(TABLE, "id = ?", arrayOf(id.toString()))
    }

    @Synchronized
    fun clear(token: String) {
        writableDatabase.delete(TABLE, "token = ?", arrayOf(token))
    }

    @Synchronized
    fun size(): Int {
        readableDatabase.rawQuery("SELECT count(*) FROM $TABLE", null).use { row ->
            return if (row.moveToFirst()) row.getInt(0) else 0
        }
    }
}
