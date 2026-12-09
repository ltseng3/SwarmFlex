import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.example.data.Group;

/** Export lifecycle fields from the pinned bundled OpenDC task table. */
public class TaskCsv {
    private static final String[] FIELDS = {"task_id", "timestamp", "timestamp_absolute",
        "submission_time", "finish_time", "task_state", "num_failures"};
    public static void main(String[] args) throws Exception {
        if (args.length != 1) throw new IllegalArgumentException("usage: TaskCsv task.parquet");
        System.out.println(String.join(",", FIELDS));
        try (ParquetReader<Group> reader = new ReadParquet.GrpBuilder(
                new ReadParquet.FileSource(args[0])).build()) {
            Group row;
            while ((row = reader.read()) != null) {
                String[] values = new String[FIELDS.length];
                for (int i = 0; i < FIELDS.length; i++) {
                    int index = row.getType().getFieldIndex(FIELDS[i]);
                    values[i] = row.getFieldRepetitionCount(index) == 0 ? "" :
                        row.getValueToString(index, 0);
                }
                System.out.println(String.join(",", values));
            }
        }
    }
}
