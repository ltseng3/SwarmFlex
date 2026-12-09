/* Convert a site-local CSV to OpenDT-bundled OpenDC Parquet input with exact required schemas.
 * Only the OpenDC adapter invokes this helper.  No job data is published on the federation bus.
 */
import java.io.*;
import java.nio.file.*;
import org.apache.parquet.io.OutputFile;
import org.apache.parquet.io.PositionOutputStream;
import org.apache.parquet.hadoop.ParquetWriter;
import org.apache.parquet.hadoop.example.ExampleParquetWriter;
import org.apache.parquet.example.data.Group;
import org.apache.parquet.example.data.simple.SimpleGroupFactory;
import org.apache.parquet.schema.MessageType;
import org.apache.parquet.schema.MessageTypeParser;
import org.apache.parquet.hadoop.metadata.CompressionCodecName;

public final class WriteWorkload {
  static class DiskFile implements OutputFile {
    final Path path;
    DiskFile(Path path) { this.path = path; }
    public PositionOutputStream create(long h) throws IOException { return createFile(false); }
    public PositionOutputStream createOrOverwrite(long h) throws IOException { return createFile(true); }
    private PositionOutputStream createFile(boolean overwrite) throws IOException {
      Files.createDirectories(path.getParent());
      if (!overwrite && Files.exists(path)) throw new IOException("file exists: " + path);
      RandomAccessFile f = new RandomAccessFile(path.toFile(), "rw"); f.setLength(0);
      return new PositionOutputStream() {
        public long getPos() throws IOException { return f.getFilePointer(); }
        public void write(int b) throws IOException { f.write(b); }
        public void write(byte[] b,int off,int len) throws IOException { f.write(b,off,len); }
        public void flush() throws IOException { f.getFD().sync(); }
        public void close() throws IOException { f.close(); }
      };
    }
    public boolean supportsBlockSize() { return false; }
    public long defaultBlockSize() { return 128*1024*1024L; }
    public String getPath() { return path.toString(); }
  }
  static final MessageType TASK = MessageTypeParser.parseMessageType(
    "message schema { required int32 id; required int64 submission_time; required int64 duration; required int32 cpu_count; required double cpu_capacity; required int64 mem_capacity; }");
  static final MessageType FRAGMENT = MessageTypeParser.parseMessageType(
    "message schema { required int32 id; required int64 duration; required int32 cpu_count; required double cpu_usage; }");
  public static void main(String[] args) throws Exception {
    if (args.length != 2) throw new IllegalArgumentException("usage: WriteWorkload site_jobs.csv output_dir");
    Path csv = Paths.get(args[0]), out = Paths.get(args[1]); Files.createDirectories(out);
    SimpleGroupFactory t = new SimpleGroupFactory(TASK), f = new SimpleGroupFactory(FRAGMENT);
    int count = 0;
    try (BufferedReader in = Files.newBufferedReader(csv);
         ParquetWriter<Group> tw = ExampleParquetWriter.builder(new DiskFile(out.resolve("tasks.parquet")))
           .withType(TASK).withCompressionCodec(CompressionCodecName.UNCOMPRESSED).build();
         ParquetWriter<Group> fw = ExampleParquetWriter.builder(new DiskFile(out.resolve("fragments.parquet")))
           .withType(FRAGMENT).withCompressionCodec(CompressionCodecName.UNCOMPRESSED).build()) {
      String head = in.readLine();
      if (!"id,submission_ms,duration_ms,cpu_count,cpu_capacity_mhz,mem_mb,cpu_usage_mhz".equals(head))
        throw new IllegalArgumentException("unexpected workload header");
      String line;
      while ((line = in.readLine()) != null) {
        if (line.isBlank()) continue;
        String[] a = line.split(",", -1);
        if (a.length != 7) throw new IllegalArgumentException("expected 7 input fields");
        int id = Integer.parseInt(a[0]); long submit = Long.parseLong(a[1]);
        long duration = Long.parseLong(a[2]); int cpu = Integer.parseInt(a[3]);
        double capacity = Double.parseDouble(a[4]);long mem = Long.parseLong(a[5]);
        double usage = Double.parseDouble(a[6]);
        if (id <= 0 || submit < 0 || duration <= 0 || cpu <= 0 || capacity <= 0 ||
          !Double.isFinite(capacity) || !Double.isFinite(usage) || usage < 0 || usage > capacity || mem < 0)
          throw new IllegalArgumentException("invalid job properties for task id="+id);
        tw.write(t.newGroup().append("id",id).append("submission_time",submit)
          .append("duration",duration).append("cpu_count",cpu)
          .append("cpu_capacity",capacity).append("mem_capacity",mem));
        fw.write(f.newGroup().append("id",id).append("duration",duration)
          .append("cpu_count",cpu).append("cpu_usage",usage));
        count++;
      }
    }
    if (count == 0) throw new IllegalArgumentException("empty workload");
    System.out.println("Wrote " + count + " workload tasks to " + out);
  }
}
