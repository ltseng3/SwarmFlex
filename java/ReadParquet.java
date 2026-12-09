import java.io.*;
import java.nio.*;
import java.nio.file.*;
import org.apache.parquet.io.*;
import org.apache.parquet.hadoop.*;
import org.apache.parquet.hadoop.api.*;
import org.apache.parquet.hadoop.example.*;
import org.apache.parquet.example.data.*;
public class ReadParquet {
 static class FileSource implements InputFile {
    final java.nio.file.Path path;
    FileSource(String s) {path=Paths.get(s);}
    public long getLength() throws IOException {return Files.size(path);}
    public SeekableInputStream newStream() throws IOException {
      final RandomAccessFile f = new RandomAccessFile(path.toFile(), "r");
      return new SeekableInputStream(){
        public long getPos()throws IOException{return f.getFilePointer();}
        public void seek(long p)throws IOException{f.seek(p);}
        public int read()throws IOException{return f.read();}
        public int read(byte[] b,int o,int l)throws IOException{return f.read(b,o,l);}
        public void readFully(byte[] b)throws IOException{f.readFully(b);}
        public void readFully(byte[] b,int o,int l)throws IOException{f.readFully(b,o,l);}
        public int read(ByteBuffer b)throws IOException {int n=Math.min(b.remaining(),8192); if(n==0)return 0; byte[] x=new byte[n];n=f.read(x);if(n>0)b.put(x,0,n);return n;}
        public void readFully(ByteBuffer b)throws IOException {while(b.remaining()>0){if(read(b)<0)throw new EOFException();}}
        public void close()throws IOException{f.close();}
      };
    }
 }
 static class GrpBuilder extends ParquetReader.Builder<Group> {
   GrpBuilder(InputFile file){super(file);}
   protected ReadSupport<Group> getReadSupport(){return new GroupReadSupport();}
 }
 public static void main(String[] args)throws Exception{
    for(String p:args){
      System.out.println("FILE "+p);long count=0; double sum=0,min=Double.POSITIVE_INFINITY,max=-1;
      try (ParquetReader<Group> reader=new GrpBuilder(new FileSource(p)).build()) {
       Group g;while((g=reader.read())!=null){if(count<4)System.out.println("ROW "+count+"\n"+g.toString());
        try{double val=Double.parseDouble(g.getValueToString(g.getType().getFieldIndex("power_draw"),0)); sum+=val;min=Math.min(min,val);max=Math.max(max,val);}catch(Exception e){}
        count++;
       }
      }
      System.out.println("COUNT="+count+" SUM_POWER_W="+sum+" MIN_POWER_W="+min+" MAX_POWER_W="+max);
    }
 }
}
