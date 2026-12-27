package __BUNDLE_ID__

import android.app.Activity
import android.os.Bundle
import android.widget.Button
import android.widget.TextView

class MainActivity : Activity() {
    private var count = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        count = savedInstanceState?.getInt("count") ?: 0
        render()
        findViewById<Button>(R.id.increment).setOnClickListener {
            count += 1
            render()
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putInt("count", count)
        super.onSaveInstanceState(outState)
    }

    private fun render() {
        findViewById<TextView>(R.id.count).text = getString(R.string.count, count)
    }
}
