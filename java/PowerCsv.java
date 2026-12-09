import java.io.*;
import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.example.data.Group;
public class PowerCsv {
 public static void main(String[] args) throws Exception {
  System.out.println("timestamp_absolute,power_w,energy_j,cluster");
  try(ParquetReader<Group> r =new ReadParquet.GrpBuilder(new ReadParquet.FileSource(args[0])).build()){
   Group g;while((g=r.read())!=null){
    System.out.println(g.getValueToString(g.getType().getFieldIndex("timestamp_absolute"),0)+","+
     g.getValueToString(g.getType().getFieldIndex("power_draw"),0)+","+
     g.getValueToString(g.getType().getFieldIndex("energy_usage"),0)+","+
     g.getValueToString(g.getType().getFieldIndex("cluster_name"),0));
   }
  }
 }
}
